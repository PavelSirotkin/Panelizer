"""Сведение штрихованных Gerber-заливок (DipTrace и аналоги) в регионы G36/G37.

Выполняется опционально при экспорте (кроме слоя «Контур»):
- Объединяются только подряд идущие тёмные линии круглой апертурой одного диаметра
  в сериях длиной не менее ``HATCH_MIN_RUN``.
- Отделяются реальные заливки (``2 * S / P > FILL_WIDTH_RATIO * d``) от узких
  дорожек и букв шелкографии — последние остаются исходными ``go.Line``.
- Контур каждой заливки упрощается с допуском ``SIMPLIFY_TOLERANCE_MM`` (2 мкм,
  ``preserve_topology=True``).
- Вырезы (отверстия) подключаются к внешнему контуру непересекающимися мостиками
  (cut-in / keyhole по алгоритму Эберли), поэтому каждый полигон выводится как один
  ``%LPD*%`` ``go.Region`` без риска стереть ранние примитивы через ``%LPC*%``.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import shapely
from gerbonara import apertures as ap
from gerbonara import graphic_objects as go
from gerbonara.utils import MM
from shapely.geometry import (
    GeometryCollection,
    LineString,
    MultiPolygon,
    Point,
)
from shapely.geometry import (
    Polygon as ShapelyPolygon,
)
from shapely.geometry.base import BaseGeometry
from shapely.geometry.polygon import orient
from shapely.ops import unary_union

__all__ = [
    "FILL_WIDTH_RATIO",
    "HATCH_MIN_RUN",
    "SIMPLIFY_TOLERANCE_MM",
    "HatchStats",
    "normalize_gerber_objects",
    "polygon_to_keyhole_outline",
]

#: Наименьшая серия подряд идущих тёмных линий, которую имеет смысл сводить.
HATCH_MIN_RUN: int = 30

#: Порог ширины заливки: 2 * площадь / периметр > FILL_WIDTH_RATIO * диаметр.
FILL_WIDTH_RATIO: float = 1.5

#: Допуск упрощения контура (мм), preserve_topology=True (2 мкм).
SIMPLIFY_TOLERANCE_MM: float = 0.002

_ARC_SAGITTA_MM = 0.001
_MIN_ARC_SEGMENTS = 8
_MAX_ARC_SEGMENTS = 32
_EPS = 1e-9
_AREA_EPS = 1e-12
_ROUND_DIGITS = 6

Coord2D = tuple[float, float]


@dataclass(frozen=True, slots=True)
class HatchStats:
    """Сводка выполненного сведения штриховки."""

    runs: int = 0
    strokes: int = 0
    regions: int = 0


def _circle_diameter_mm(obj: Any) -> float | None:
    """Вернуть диаметр в мм, если объект — тёмная линия круглой апертурой."""
    if not (isinstance(obj, go.Line) and bool(obj.polarity_dark)):
        return None
    aperture = obj.aperture
    if not isinstance(aperture, ap.CircleAperture):
        return None
    raw_d = float(aperture.diameter)
    diam_mm = raw_d if aperture.unit == MM else float(aperture.unit.convert_to(MM, raw_d))
    if diam_mm <= 0.0:
        return None
    return diam_mm


def _line_coords_mm(obj: go.Line) -> tuple[float, float, float, float]:
    if obj.unit == MM:
        return float(obj.x1), float(obj.y1), float(obj.x2), float(obj.y2)
    conv = obj.unit.convert_to
    return (
        float(conv(MM, float(obj.x1))),
        float(conv(MM, float(obj.y1))),
        float(conv(MM, float(obj.x2))),
        float(conv(MM, float(obj.y2))),
    )


def _arc_segments(radius_mm: float) -> int:
    """Число сегментов на полуокружность при прогибе дуги <= _ARC_SAGITTA_MM."""
    if radius_mm <= _ARC_SAGITTA_MM:
        return _MIN_ARC_SEGMENTS
    cos_val = max(-1.0, min(1.0, 1.0 - _ARC_SAGITTA_MM / radius_mm))
    half_angle = math.acos(cos_val)
    if half_angle <= 0.0:
        return _MAX_ARC_SEGMENTS
    n = math.ceil(math.pi / (2.0 * half_angle))
    return max(_MIN_ARC_SEGMENTS, min(_MAX_ARC_SEGMENTS, int(n)))


def _build_capsules(
    coords_mm: np.ndarray,
    diameter_mm: float,
) -> list[BaseGeometry]:
    """Построить капсулы (отрезки с круглыми торцами) векторно в NumPy/Shapely."""
    count = len(coords_mm)
    radius = diameter_mm / 2.0
    n_arc = _arc_segments(radius)
    x1 = coords_mm[:, 0]
    y1 = coords_mm[:, 1]
    x2 = coords_mm[:, 2]
    y2 = coords_mm[:, 3]
    dx = x2 - x1
    dy = y2 - y1
    seg_len = np.hypot(dx, dy)

    shapes: list[BaseGeometry | None] = [None] * count
    nonzero_idx = np.nonzero(seg_len > _EPS)[0]
    if len(nonzero_idx) > 0:
        angles = np.arctan2(dy[nonzero_idx], dx[nonzero_idx])
        offsets_end = np.linspace(-math.pi / 2.0, math.pi / 2.0, n_arc + 1)
        offsets_start = np.linspace(math.pi / 2.0, 1.5 * math.pi, n_arc + 1)

        ang_end = angles[:, None] + offsets_end[None, :]
        ang_start = angles[:, None] + offsets_start[None, :]

        px_end = x2[nonzero_idx, None] + radius * np.cos(ang_end)
        py_end = y2[nonzero_idx, None] + radius * np.sin(ang_end)
        px_start = x1[nonzero_idx, None] + radius * np.cos(ang_start)
        py_start = y1[nonzero_idx, None] + radius * np.sin(ang_start)

        ring_x = np.concatenate((px_end, px_start), axis=1)
        ring_y = np.concatenate((py_end, py_start), axis=1)
        rings = np.stack((ring_x, ring_y), axis=2)

        polys = shapely.polygons(rings)
        valid = shapely.is_valid(polys)
        for slot, idx in enumerate(nonzero_idx.tolist()):
            if valid[slot]:
                shapes[idx] = polys[slot]

    result: list[BaseGeometry] = []
    for idx, shape in enumerate(shapes):
        if shape is not None:
            result.append(shape)
        elif seg_len[idx] > _EPS:
            line_geom = LineString(
                [(float(x1[idx]), float(y1[idx])), (float(x2[idx]), float(y2[idx]))]
            )
            result.append(line_geom.buffer(radius, quad_segs=n_arc))
        else:
            result.append(Point(float(x1[idx]), float(y1[idx])).buffer(radius, quad_segs=n_arc))
    return result


def _extract_polygons(geom: BaseGeometry) -> list[ShapelyPolygon]:
    """Рекурсивно извлечь непустые полигоны из произвольной геометрии Shapely."""
    if geom.is_empty:
        return []
    if isinstance(geom, ShapelyPolygon):
        return [geom] if geom.area > _EPS else []
    if isinstance(geom, (MultiPolygon, GeometryCollection)):
        out: list[ShapelyPolygon] = []
        for sub in geom.geoms:
            out.extend(_extract_polygons(sub))
        return out
    return []


def _signed_area(ring: Sequence[Coord2D]) -> float:
    n = len(ring)
    if n < 3:
        return 0.0
    total = 0.0
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        total += x1 * y2 - x2 * y1
    return 0.5 * total


def _clean_ring(coords: Iterable[Sequence[float]], *, ccw: bool) -> list[Coord2D]:
    """Округлить до 1 нм (точность RS-274X 4.6), убрать дубликаты и задать ориентацию."""
    pts: list[Coord2D] = []
    for raw in coords:
        pt = (round(float(raw[0]), _ROUND_DIGITS), round(float(raw[1]), _ROUND_DIGITS))
        if not pts or pts[-1] != pt:
            pts.append(pt)
    while len(pts) > 1 and pts[0] == pts[-1]:
        pts.pop()
    if len(pts) < 3:
        return []
    area = _signed_area(pts)
    if abs(area) <= _AREA_EPS:
        return []
    if (ccw and area < 0.0) or (not ccw and area > 0.0):
        pts.reverse()
    return pts


def _cross(ax: float, ay: float, bx: float, by: float) -> float:
    return ax * by - ay * bx


def _dot(ax: float, ay: float, bx: float, by: float) -> float:
    return ax * bx + ay * by


def _point_in_triangle_inclusive(
    px: float,
    py: float,
    ax: float,
    ay: float,
    bx: float,
    by: float,
    cx: float,
    cy: float,
) -> bool:
    """Проверить, лежит ли точка P внутри или на границе треугольника (A, B, C)."""
    c1 = _cross(bx - ax, by - ay, px - ax, py - ay)
    c2 = _cross(cx - bx, cy - by, px - bx, py - by)
    c3 = _cross(ax - cx, ay - cy, px - cx, py - cy)
    tri_area = _cross(bx - ax, by - ay, cx - ax, cy - ay)
    if abs(tri_area) <= _AREA_EPS:
        # Вырожденный треугольник: точка должна лежать на отрезке [A, C] или [A, B].
        min_x = min(ax, bx, cx) - _EPS
        max_x = max(ax, bx, cx) + _EPS
        min_y = min(ay, by, cy) - _EPS
        max_y = max(ay, by, cy) + _EPS
        return min_x <= px <= max_x and min_y <= py <= max_y and abs(c1) <= _AREA_EPS
    if tri_area > 0.0:
        return c1 >= -_AREA_EPS and c2 >= -_AREA_EPS and c3 >= -_AREA_EPS
    return c1 <= _AREA_EPS and c2 <= _AREA_EPS and c3 <= _AREA_EPS


def _is_reflex_vertex(outer: Sequence[Coord2D], idx: int) -> bool:
    """Проверить, является ли вершина рефлексной (внутренний угол >= 180° для CCW)."""
    n = len(outer)
    px, py = outer[(idx - 1) % n]
    cx, cy = outer[idx]
    nx, ny = outer[(idx + 1) % n]
    return _cross(cx - px, cy - py, nx - cx, ny - cy) <= _AREA_EPS


def _find_bridge_target(outer: Sequence[Coord2D], m_pt: Coord2D) -> Coord2D:
    """Найти видимую вершину P текущего внешнего контура для мостика из M."""
    mx, my = m_pt
    n = len(outer)
    best_ix = math.inf
    hit_edge: tuple[int, int] | None = None
    hit_vertex: Coord2D | None = None

    for i in range(n):
        j = (i + 1) % n
        ax, ay = outer[i]
        bx, by = outer[j]

        if abs(ay - my) <= _EPS and abs(by - my) <= _EPS:
            if max(ax, bx) >= mx - _EPS:
                ix = max(mx, min(ax, bx))
                if ix < best_ix - _EPS:
                    best_ix = ix
                    hit_edge = (i, j)
                    hit_vertex = (ax, ay) if abs(ax - ix) <= _EPS else (
                        (bx, by) if abs(bx - ix) <= _EPS else None
                    )
            continue

        # Пересечение луча +X с ребром (a, b): учитываем только строго восходящие/нисходящие
        # через my интервалы, чтобы избежать пропусков на концах.
        if (ay <= my <= by) or (by <= my <= ay):
            dy = by - ay
            if abs(dy) <= _EPS:
                continue
            t = (my - ay) / dy
            ix = ax + t * (bx - ax)
            if ix < mx - _EPS:
                continue
            if ix < best_ix - _EPS:
                best_ix = ix
                hit_edge = (i, j)
                if abs(ax - ix) <= _EPS and abs(ay - my) <= _EPS:
                    hit_vertex = (ax, ay)
                elif abs(bx - ix) <= _EPS and abs(by - my) <= _EPS:
                    hit_vertex = (bx, by)
                else:
                    hit_vertex = None
            elif abs(ix - best_ix) <= _EPS and hit_vertex is None:
                if abs(ax - ix) <= _EPS and abs(ay - my) <= _EPS:
                    hit_vertex = (ax, ay)
                elif abs(bx - ix) <= _EPS and abs(by - my) <= _EPS:
                    hit_vertex = (bx, by)

    if hit_vertex is not None:
        return hit_vertex

    if hit_edge is None:
        # Запасной случай при предельной погрешности округления: ближайшая правая вершина.
        candidates = [pt for pt in outer if pt[0] >= mx - _EPS]
        if not candidates:
            return min(outer, key=lambda pt: (pt[0] - mx) ** 2 + (pt[1] - my) ** 2)
        return min(candidates, key=lambda pt: (pt[0] - mx) ** 2 + (pt[1] - my) ** 2)

    i, j = hit_edge
    pa = outer[i]
    pb = outer[j]
    p_pt = pa if pa >= pb else pb
    ix = best_ix

    # Поиск рефлексных вершин внутри или на границе треугольника (M, I, P).
    best_r: Coord2D | None = None
    best_slope = math.inf
    best_dist_sq = math.inf
    for idx, r_pt in enumerate(outer):
        if r_pt in (p_pt, m_pt):
            continue
        rx, ry = r_pt
        if rx < mx - _EPS:
            continue
        if not _is_reflex_vertex(outer, idx):
            continue
        if not _point_in_triangle_inclusive(rx, ry, mx, my, ix, my, p_pt[0], p_pt[1]):
            continue
        dx = rx - mx
        dy = abs(ry - my)
        slope = dy / max(dx, 1e-15)
        dist_sq = dx * dx + dy * dy
        if slope < best_slope - 1e-12 or (
            abs(slope - best_slope) <= 1e-12 and dist_sq < best_dist_sq
        ):
            best_slope = slope
            best_dist_sq = dist_sq
            best_r = r_pt

    return best_r if best_r is not None else p_pt


def _pick_outer_occurrence(
    outer: Sequence[Coord2D],
    target: Coord2D,
    m_pt: Coord2D,
) -> int:
    """Выбрать правильное вхождение вершины target, если она повторяется после мостиков."""
    indices = [idx for idx, pt in enumerate(outer) if pt == target]
    if len(indices) == 1:
        return indices[0]

    n = len(outer)
    mx, my = m_pt
    tx, ty = target
    vx_m = mx - tx
    vy_m = my - ty

    strict_matches: list[int] = []
    weak_matches: list[int] = []

    for idx in indices:
        nx, ny = outer[(idx + 1) % n]
        px, py = outer[(idx - 1) % n]
        vx_next, vy_next = nx - tx, ny - ty
        vx_prev, vy_prev = px - tx, py - ty

        turn = _cross(vx_next, vy_next, vx_prev, vy_prev)
        c_next = _cross(vx_next, vy_next, vx_m, vy_m)
        c_prev = _cross(vx_m, vy_m, vx_prev, vy_prev)

        if turn > _AREA_EPS:
            if c_next > _AREA_EPS and c_prev > _AREA_EPS:
                strict_matches.append(idx)
            elif c_next >= -_AREA_EPS and c_prev >= -_AREA_EPS:
                weak_matches.append(idx)
        elif turn < -_AREA_EPS:
            if c_next > _AREA_EPS or c_prev > _AREA_EPS:
                strict_matches.append(idx)
            elif c_next >= -_AREA_EPS or c_prev >= -_AREA_EPS:
                weak_matches.append(idx)
        else:
            # Коллинеарные смежные рёбра: либо гладкое ребро (dot < 0),
            # либо развёрнутый угол 360° вокруг обратного мостика (dot > 0).
            if _dot(vx_next, vy_next, vx_prev, vy_prev) > 0.0:
                if abs(c_next) > _AREA_EPS or _dot(vx_next, vy_next, vx_m, vy_m) < 0.0:
                    strict_matches.append(idx)
                else:
                    weak_matches.append(idx)
            elif c_next > _AREA_EPS:
                strict_matches.append(idx)
            elif c_next >= -_AREA_EPS:
                weak_matches.append(idx)

    if strict_matches:
        return strict_matches[0]
    if weak_matches:
        return weak_matches[0]
    return indices[0]


def polygon_to_keyhole_outline(polygon: ShapelyPolygon) -> list[Coord2D]:
    """Преобразовать полигон Shapely (с вырезами) в один замкнутый cut-in / keyhole контур."""
    oriented = orient(polygon, sign=1.0)
    outer = _clean_ring(oriented.exterior.coords, ccw=True)
    if len(outer) < 3:
        return []

    holes: list[tuple[Coord2D, int, list[Coord2D]]] = []
    for interior in oriented.interiors:
        hole = _clean_ring(interior.coords, ccw=False)
        if len(hole) < 3:
            continue
        m_idx = max(range(len(hole)), key=lambda i: (hole[i][0], hole[i][1]))
        holes.append((hole[m_idx], m_idx, hole))

    # Сортировка по убыванию rightmost-вершины гарантирует, что ранее встроенные
    # мостики не окажутся на луче +X последующих вырезов (алгоритм Эберли).
    holes.sort(key=lambda item: (item[0][0], item[0][1]), reverse=True)

    for m_pt, m_idx, hole in holes:
        target = _find_bridge_target(outer, m_pt)
        p_idx = _pick_outer_occurrence(outer, target, m_pt)
        rot_hole = hole[m_idx:] + hole[:m_idx]
        if target == m_pt:
            outer = [*outer[: p_idx + 1], *rot_hole[1:], target, *outer[p_idx + 1 :]]
        else:
            outer = [*outer[: p_idx + 1], *rot_hole, m_pt, target, *outer[p_idx + 1 :]]

    dedup: list[Coord2D] = []
    for pt in outer:
        if not dedup or dedup[-1] != pt:
            dedup.append(pt)
    while len(dedup) > 1 and dedup[0] == dedup[-1]:
        dedup.pop()
    if len(dedup) < 3:
        return []
    dedup.append(dedup[0])
    return dedup


def _merge_run(
    run: Sequence[go.Line],
    diameter_mm: float,
    simplify_tolerance_mm: float,
) -> tuple[list[Any], int, int] | None:
    coords = np.asarray([_line_coords_mm(item) for item in run], dtype=np.float64)
    shapes = _build_capsules(coords, diameter_mm)
    pieces = _extract_polygons(unary_union(shapes))

    wide = [
        idx
        for idx, piece in enumerate(pieces)
        if piece.length > 0.0
        and (2.0 * piece.area / piece.length) > FILL_WIDTH_RATIO * diameter_mm
    ]
    if not wide:
        return None

    wide_set = set(wide)
    thin = [idx for idx in range(len(pieces)) if idx not in wide_set]
    kept: list[go.Line] = []
    if thin:
        middles = shapely.points(
            np.column_stack(
                (
                    (coords[:, 0] + coords[:, 2]) * 0.5,
                    (coords[:, 1] + coords[:, 3]) * 0.5,
                )
            )
        )
        hits = shapely.STRtree([pieces[idx] for idx in thin]).query(
            middles, predicate="intersects"
        )
        in_thin = set(hits[0].tolist())
        kept = [item for idx, item in enumerate(run) if idx in in_thin]

    regions: list[go.Region] = []
    for idx in wide:
        piece = pieces[idx]
        target = (
            piece.simplify(simplify_tolerance_mm, preserve_topology=True)
            if simplify_tolerance_mm > 0.0
            else piece
        )
        for poly in _extract_polygons(target):
            if poly.area <= _EPS:
                continue
            outline = polygon_to_keyhole_outline(poly)
            if len(outline) >= 4:
                regions.append(go.Region(outline=outline, polarity_dark=True, unit=MM))

    if not regions:
        return None

    region_count = len(regions)
    replaced: list[Any] = [*regions, *kept]
    return replaced, len(run) - len(kept), region_count


def normalize_gerber_objects(
    objects: Sequence[Any],
    *,
    min_run: int = HATCH_MIN_RUN,
    simplify_tolerance_mm: float = SIMPLIFY_TOLERANCE_MM,
) -> tuple[list[Any], HatchStats]:
    """Свести серии перекрывающихся тёмных штрихов в компактные ``go.Region``."""
    count = len(objects)
    out: list[Any] = []
    runs = 0
    strokes = 0
    regions = 0

    i = 0
    while i < count:
        first = objects[i]
        diam = _circle_diameter_mm(first)
        if diam is None:
            out.append(first)
            i += 1
            continue
        diam_key = round(diam * 1_000_000.0)
        j = i + 1
        while j < count:
            next_diam = _circle_diameter_mm(objects[j])
            if next_diam is None or round(next_diam * 1_000_000.0) != diam_key:
                break
            j += 1

        if j - i >= min_run:
            merged = _merge_run(objects[i:j], diam, simplify_tolerance_mm)
        else:
            merged = None

        if merged is None:
            out.extend(objects[i:j])
        else:
            replaced, merged_strokes, merged_regions = merged
            out.extend(replaced)
            runs += 1
            strokes += merged_strokes
            regions += merged_regions
        i = j

    if runs == 0:
        return list(objects), HatchStats()
    return out, HatchStats(runs=runs, strokes=strokes, regions=regions)
