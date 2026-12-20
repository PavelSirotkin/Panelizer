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

from .gerber_io import GerberSource

__all__ = [
    "COPPER_COLOR",
    "SUBSTRATE_COLOR",
    "CellRenderer",
]

SUBSTRATE_COLOR = QColor("#1b2620")
COPPER_COLOR = QColor("#d9a441")
MAX_IMAGE_DIM_PX = 1024


@dataclass(frozen=True, slots=True)
class _RenderKey:
    path: Path
    mirror_x: bool
    negative: bool
    negative_margin_mm: float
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
        pen = QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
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
            width,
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
        source: GerberSource,
        *,
        mirror_x: bool,
        negative: bool,
        negative_margin_mm: float,
        max_px: int = MAX_IMAGE_DIM_PX,
    ) -> QImage:
        """Вернуть QImage ячейки с учётом зеркала и негатива."""
        margin = float(negative_margin_mm) if negative else 0.0
        eff_w = max(source.width_mm + 2.0 * margin, 1e-3)
        eff_h = max(source.height_mm + 2.0 * margin, 1e-3)

        scale = min(max_px / eff_w, max_px / eff_h)
        width_px = max(16, round(eff_w * scale))
        height_px = max(16, round(eff_h * scale))

        key = _RenderKey(
            path=source.path,
            mirror_x=mirror_x,
            negative=negative,
            negative_margin_mm=margin,
            width_px=width_px,
            height_px=height_px,
        )
        cached = self._images.get(key)
        if cached is not None:
            return cached

        image = QImage(width_px, height_px, QImage.Format.Format_ARGB32)
        bg = COPPER_COLOR if negative else SUBSTRATE_COLOR
        image.fill(bg)

        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        sx = width_px / eff_w
        sy = height_px / eff_h
        transform = QTransform()
        # Переход из Gerber (Y вверх) в координаты изображения (Y вниз).
        transform.translate(0.0, float(height_px))
        transform.scale(sx, -sy)
        if mirror_x:
            transform.translate(eff_w, 0.0)
            transform.scale(-1.0, 1.0)
        if margin != 0.0:
            transform.translate(margin, margin)
        painter.setTransform(transform)

        for prim in self._get_primitives(source):
            _draw_primitive(
                painter,
                prim,
                copper=COPPER_COLOR,
                substrate=SUBSTRATE_COLOR,
                negative=negative,
            )

        painter.end()
        self._images[key] = image
        return image
