"""Рендеринг Gerber-слоя ячейки в кэшируемый QImage."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gerbonara import graphic_primitives as gp
from gerbonara.utils import MM
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QTransform

from .gerber_io import DrillSource, GerberSource

__all__ = [
    "COPPER_COLOR",
    "DRILL_FILL_COLOR",
    "DRILL_RING_COLOR",
    "SUBSTRATE_COLOR",
    "CellRenderer",
]

SUBSTRATE_COLOR = QColor("#1b2620")
COPPER_COLOR = QColor("#d9a441")
DRILL_FILL_COLOR = QColor("#0f141a")
DRILL_RING_COLOR = QColor("#8fb4d8")
MAX_IMAGE_DIM_PX = 1024
# 2× supersampling без сглаживания на внутреннем буфере устраняет полупрозрачные
# швы на стыках перекрывающихся линий заливки DipTrace (conflation artifacts).
_SSAA_FACTOR = 2


@dataclass(frozen=True, slots=True)
class _RenderKey:
    path: Path | None
    drill_path: Path | None
    drill_name: str
    drill_counts: tuple[int, int]
    ref_origin_x_mm: float
    ref_origin_y_mm: float
    ref_width_mm: float
    ref_height_mm: float
    layer_color: str
    mirror_x: bool
    negative: bool
    rotation_deg: int
    min_stroke_px: float
    width_px: int
    height_px: int


def _arc_points(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    cx: float,
    cy: float,
    clockwise: bool,
    step_rad: float = math.radians(4.0),
) -> list[tuple[float, float]]:
    radius = math.hypot(x1 - cx, y1 - cy)
    if radius <= 1e-9:
        return [(x1, y1), (x2, y2)]

    start = math.atan2(y1 - cy, x1 - cx)
    end = math.atan2(y2 - cy, x2 - cx)

    if math.hypot(x2 - x1, y2 - y1) <= 1e-7:
        sweep = -2.0 * math.pi if clockwise else 2.0 * math.pi
    else:
        delta = end - start
        if clockwise:
            while delta >= 0.0:
                delta -= 2.0 * math.pi
            sweep = delta
        else:
            while delta <= 0.0:
                delta += 2.0 * math.pi
            sweep = delta

    steps = max(4, min(256, math.ceil(abs(sweep) / step_rad)))
    pts: list[tuple[float, float]] = []
    for i in range(steps + 1):
        ang = start + sweep * (i / steps)
        pts.append((cx + radius * math.cos(ang), cy + radius * math.sin(ang)))
    return pts


def _extract_primitives(source: GerberSource) -> list[Any]:
    primitives: list[Any] = []
    for obj in source.gerber.objects:
        primitives.extend(obj.to_primitives(unit=MM))
    return primitives


def _draw_primitive(
    painter: QPainter,
    prim: Any,
    *,
    copper: QColor,
    substrate: QColor,
    negative: bool,
    min_stroke_mm: float = 0.0,
) -> None:
    is_dark = bool(prim.polarity_dark)
    if negative:
        is_dark = not is_dark
    color = copper if is_dark else substrate

    if isinstance(prim, gp.Circle):
        r = float(prim.r)
        if r <= 0.0:
            return
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(QPointF(float(prim.x), float(prim.y)), r, r)
        return

    if isinstance(prim, gp.Rectangle):
        w = float(prim.w)
        h = float(prim.h)
        if w <= 0.0 or h <= 0.0:
            return
        painter.save()
        painter.translate(float(prim.x), float(prim.y))
        rot = float(prim.rotation)
        if abs(rot) > 1e-12:
            painter.rotate(math.degrees(rot))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRect(QRectF(-w / 2.0, -h / 2.0, w, h))
        painter.restore()
        return

    if isinstance(prim, gp.Line):
        width = float(prim.width)
        if width <= 0.0:
            return
        draw_width = max(width, min_stroke_mm)
        pen = QPen(color, draw_width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawLine(
            QPointF(float(prim.x1), float(prim.y1)),
            QPointF(float(prim.x2), float(prim.y2)),
        )
        return

    if isinstance(prim, gp.Arc):
        width = float(prim.width)
        if width <= 0.0:
            return
        draw_width = max(width, min_stroke_mm)
        pts = _arc_points(
            float(prim.x1),
            float(prim.y1),
            float(prim.x2),
            float(prim.y2),
            float(prim.cx),
            float(prim.cy),
            bool(prim.clockwise),
        )
        path = QPainterPath(QPointF(pts[0][0], pts[0][1]))
        for px, py in pts[1:]:
            path.lineTo(px, py)
        pen = QPen(
            color,
            draw_width,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        return

    if isinstance(prim, gp.ArcPoly):
        outline = prim.outline
        count = len(outline)
        if count < 3:
            return
        arc_centers = prim.arc_centers
        path = QPainterPath()
        first = True
        for i in range(count):
            x1, y1 = float(outline[i][0]), float(outline[i][1])
            x2, y2 = float(outline[(i + 1) % count][0]), float(outline[(i + 1) % count][1])
            seg_arc = (
                arc_centers[i] if arc_centers is not None and i < len(arc_centers) else None
            )
            if seg_arc is None or seg_arc[1][0] is None or seg_arc[1][1] is None:
                if first:
                    path.moveTo(x1, y1)
                    first = False
                path.lineTo(x2, y2)
            else:
                cw, (cx, cy) = seg_arc
                pts = _arc_points(x1, y1, x2, y2, float(cx), float(cy), bool(cw))
                if first:
                    path.moveTo(pts[0][0], pts[0][1])
                    first = False
                for px, py in pts[1:]:
                    path.lineTo(px, py)
        path.closeSubpath()
        path.setFillRule(Qt.FillRule.WindingFill)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPath(path)


class CellRenderer:
    """Кэширует извлечённые примитивы и готовые растры ячеек."""

    def __init__(self) -> None:
        self._primitives: dict[Path, list[Any]] = {}
        self._images: dict[_RenderKey, QImage] = {}

    def clear_cache(self) -> None:
        self._primitives.clear()
        self._images.clear()

    def _get_primitives(self, source: GerberSource) -> list[Any]:
        prims = self._primitives.get(source.path)
        if prims is None:
            prims = _extract_primitives(source)
            self._primitives[source.path] = prims
        return prims

    def render(
        self,
        source: GerberSource | None,
        *,
        drill: DrillSource | None = None,
        ref_origin_x_mm: float | None = None,
        ref_origin_y_mm: float | None = None,
        ref_width_mm: float | None = None,
        ref_height_mm: float | None = None,
        layer_color: QColor = COPPER_COLOR,
        mirror_x: bool = False,
        negative: bool = False,
        rotation_deg: int = 0,
        min_stroke_px: float = 0.0,
        max_px: int = MAX_IMAGE_DIM_PX,
    ) -> QImage:
        """Вернуть QImage ячейки в единой опорной рамке с учётом цвета слоя и сверловки."""
        if source is None and drill is None:
            raise ValueError("не заданы ни Gerber, ни Excellon для отрисовки")

        rot = rotation_deg % 360
        if rot not in (0, 90, 180, 270):
            raise ValueError(f"угол поворота должен быть кратен 90° (получено {rotation_deg}°)")

        anchor = source if source is not None else drill
        assert anchor is not None
        rox = anchor.origin_x_mm if ref_origin_x_mm is None else ref_origin_x_mm
        roy = anchor.origin_y_mm if ref_origin_y_mm is None else ref_origin_y_mm
        raw_w = max(anchor.width_mm if ref_width_mm is None else ref_width_mm, 1e-3)
        raw_h = max(anchor.height_mm if ref_height_mm is None else ref_height_mm, 1e-3)
        out_w, out_h = (raw_h, raw_w) if rot in (90, 270) else (raw_w, raw_h)
        use_negative = negative if source is not None else False

        scale = min(max_px / out_w, max_px / out_h)
        width_px = max(16, round(out_w * scale))
        height_px = max(16, round(out_h * scale))

        color_key = layer_color.name()
        key = _RenderKey(
            path=source.path if source is not None else None,
            drill_path=drill.path if drill is not None else None,
            drill_name=drill.name if drill is not None else "",
            drill_counts=(len(drill.holes), len(drill.slots)) if drill is not None else (0, 0),
            ref_origin_x_mm=round(rox, 5),
            ref_origin_y_mm=round(roy, 5),
            ref_width_mm=round(raw_w, 5),
            ref_height_mm=round(raw_h, 5),
            layer_color=color_key,
            mirror_x=mirror_x,
            negative=use_negative,
            rotation_deg=rot,
            min_stroke_px=round(min_stroke_px, 2),
            width_px=width_px,
            height_px=height_px,
        )
        cached = self._images.get(key)
        if cached is not None:
            return cached

        hi_w = width_px * _SSAA_FACTOR
        hi_h = height_px * _SSAA_FACTOR
        hi_image = QImage(hi_w, hi_h, QImage.Format.Format_ARGB32)
        bg = layer_color if use_negative else SUBSTRATE_COLOR
        hi_image.fill(bg)

        painter = QPainter(hi_image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)

        sx = hi_w / out_w
        sy = hi_h / out_h
        transform = QTransform()
        # Переход из Gerber (Y вверх) в координаты изображения (Y вниз).
        transform.translate(0.0, float(hi_h))
        transform.scale(sx, -sy)
        if mirror_x:
            transform.translate(out_w, 0.0)
            transform.scale(-1.0, 1.0)
        if rot == 90:
            transform.translate(0.0, raw_w)
            transform.rotate(-90.0)
        elif rot == 180:
            transform.translate(raw_w, raw_h)
            transform.rotate(180.0)
        elif rot == 270:
            transform.translate(raw_h, 0.0)
            transform.rotate(90.0)
        painter.setTransform(transform)

        if source is not None:
            min_stroke_mm = (min_stroke_px / scale) if min_stroke_px > 0.0 else 0.0
            painter.save()
            painter.translate(source.origin_x_mm - rox, source.origin_y_mm - roy)
            for prim in self._get_primitives(source):
                _draw_primitive(
                    painter,
                    prim,
                    copper=layer_color,
                    substrate=SUBSTRATE_COLOR,
                    negative=use_negative,
                    min_stroke_mm=min_stroke_mm,
                )
            painter.restore()

        if drill is not None:
            self._draw_drill(painter, drill, ref_ox=rox, ref_oy=roy)

        painter.end()
        image = hi_image.scaled(
            width_px,
            height_px,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self._images[key] = image
        return image

    def _draw_drill(
        self,
        painter: QPainter,
        drill: DrillSource,
        *,
        ref_ox: float,
        ref_oy: float,
    ) -> None:
        ring_pen = QPen(DRILL_RING_COLOR, float(_SSAA_FACTOR))
        ring_pen.setCosmetic(True)

        # Пазы (G85)
        for slot in drill.slots:
            x1 = slot.x1_mm - ref_ox
            y1 = slot.y1_mm - ref_oy
            x2 = slot.x2_mm - ref_ox
            y2 = slot.y2_mm - ref_oy
            p1 = QPointF(x1, y1)
            p2 = QPointF(x2, y2)
            edge_pen = QPen(
                DRILL_RING_COLOR,
                slot.diameter_mm,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
            painter.setPen(edge_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawLine(p1, p2)
            fill_pen = QPen(
                DRILL_FILL_COLOR,
                max(slot.diameter_mm * 0.72, 0.05),
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
            painter.setPen(fill_pen)
            painter.drawLine(p1, p2)

        # Круглые отверстия
        painter.setPen(ring_pen)
        painter.setBrush(DRILL_FILL_COLOR)
        for hole in drill.holes:
            r = hole.diameter_mm / 2.0
            painter.drawEllipse(QPointF(hole.x_mm - ref_ox, hole.y_mm - ref_oy), r, r)
