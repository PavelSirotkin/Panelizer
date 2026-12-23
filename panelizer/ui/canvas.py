"""Рабочее поле: сетка ячеек, рендер Gerber, выделение, зум и панорамирование."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QContextMenuEvent,
    QFont,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QResizeEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import QMenu, QWidget

from panelizer.gerber_io import FIDUCIAL_DIAMETER_MM
from panelizer.layers import LAYER_META, LayerId
from panelizer.model import (
    CellId,
    CellPath,
    CellPlacement,
    PanelLayout,
    PanelModel,
    format_cell_label,
    make_cell_id,
    parse_cell_id,
)
from panelizer.render import COPPER_COLOR, CellRenderer

__all__ = ["PanelCanvas"]

_BG_COLOR = QColor("#13171d")
_DOT_COLOR = QColor("#222a35")
_GRID_BG_COLOR = QColor("#1b212a")
_GRID_BORDER_COLOR = QColor("#364152")
_EMPTY_FILL = QColor("#212832")
_EMPTY_HOVER_FILL = QColor("#293240")
_EMPTY_BORDER = QColor("#3b4656")
_OCCUPIED_BORDER = QColor("#4d5b70")
_SELECT_FILL = QColor(59, 130, 246, 58)
_SELECT_BORDER = QColor("#3b82f6")
_HOVER_BORDER = QColor("#f0c674")
_BADGE_BG = QColor(15, 20, 28, 220)
_BADGE_BORDER = QColor(74, 90, 112, 200)
_BADGE_TEXT = QColor("#e6edf3")
_EMPTY_TEXT = QColor("#6d7888")
_DIM_TEXT = QColor("#7d8898")
_HINT_BG = QColor(20, 25, 33, 210)
_HINT_BORDER = QColor("#2d3643")
_HINT_TEXT = QColor("#7c8798")

_FIT_PADDING_PX = 36.0
_MIN_ZOOM = 0.05
_MAX_ZOOM = 40.0
_DOT_SPACING_PX = 24
_DRAG_PAN_THRESHOLD_PX = 4.0


class PanelCanvas(QWidget):
    """Интерактивное прямоугольное поле панели."""

    selection_changed = Signal()
    layout_changed = Signal()
    cell_hovered = Signal(object)

    def __init__(self, model: PanelModel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.model = model
        self.renderer = CellRenderer()
        self.setMinimumSize(420, 280)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._scale = 1.0  # пикселей на 1 мм
        self._pan = QPointF(0.0, 0.0)
        self._user_adjusted_view = False

        self._lmb_pressed = False
        self._lmb_press_pos = QPointF()
        self._lmb_last_pos = QPointF()
        self._lmb_dragging = False

        self._panning = False
        self._pan_last = QPointF()

        self._hovered: CellId | None = None

    def fit_view(self) -> None:
        """Вписать всю сетку в текущие размеры поля."""
        layout = self.model.compute_display_layout()
        if layout.panel_width_mm <= 0.0 or layout.panel_height_mm <= 0.0:
            self._scale = 1.0
            self._pan = QPointF(0.0, 0.0)
            self.update()
            return

        avail_w = max(40.0, self.width() - 2.0 * _FIT_PADDING_PX)
        avail_h = max(40.0, self.height() - 2.0 * _FIT_PADDING_PX)
        self._scale = max(
            _MIN_ZOOM,
            min(
                _MAX_ZOOM,
                min(avail_w / layout.panel_width_mm, avail_h / layout.panel_height_mm),
            ),
        )
        draw_w = layout.panel_width_mm * self._scale
        draw_h = layout.panel_height_mm * self._scale
        self._pan = QPointF((self.width() - draw_w) / 2.0, (self.height() - draw_h) / 2.0)
        self._user_adjusted_view = False
        self.update()

    def _world_to_screen_rect(
        self,
        layout: PanelLayout,
        x_mm: float,
        y_mm: float,
        w_mm: float,
        h_mm: float,
        *,
        mirror_x: bool = False,
    ) -> QRectF:
        disp_x = (layout.panel_width_mm - (x_mm + w_mm)) if mirror_x else x_mm
        sx = self._pan.x() + disp_x * self._scale
        # В Gerber Y идёт вверх, на экране — вниз.
        top_mm = layout.panel_height_mm - (y_mm + h_mm)
        sy = self._pan.y() + top_mm * self._scale
        return QRectF(sx, sy, w_mm * self._scale, h_mm * self._scale)

    def _cell_at_pos(self, pos: QPointF) -> CellId | None:
        layout = self.model.compute_display_layout()
        mirror = self.model.settings_for().mirror_x
        for pl in layout.placements:
            rect = self._world_to_screen_rect(
                layout, pl.cell_x_mm, pl.cell_y_mm, pl.cell_w_mm, pl.cell_h_mm,
                mirror_x=mirror,
            )
            if rect.contains(pos):
                return pl.cell_id
        return None

    def cell_screen_rect(
        self,
        row: int,
        col: int,
        path: CellPath = (),
    ) -> QRectF | None:
        """Вернуть прямоугольник ячейки (или подъячейки) в координатах виджета."""
        target = make_cell_id(row, col, path)
        layout = self.model.compute_display_layout()
        mirror = self.model.settings_for().mirror_x
        for pl in layout.placements:
            if pl.cell_id == target:
                return self._world_to_screen_rect(
                    layout, pl.cell_x_mm, pl.cell_y_mm, pl.cell_w_mm, pl.cell_h_mm,
                    mirror_x=mirror,
                )
        return None

    def panel_screen_rect(self) -> QRectF:
        """Вернуть прямоугольник всей панели в координатах виджета."""
        layout = self.model.compute_display_layout()
        return self._world_to_screen_rect(
            layout, 0.0, 0.0, layout.panel_width_mm, layout.panel_height_mm
        )

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if not self._user_adjusted_view:
            self.fit_view()
        elif event.oldSize().isValid():
            dx = (event.size().width() - event.oldSize().width()) / 2.0
            dy = (event.size().height() - event.oldSize().height()) / 2.0
            self._pan += QPointF(dx, dy)
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(self.rect(), _BG_COLOR)
        self._paint_dot_grid(painter)

        layout = self.model.compute_display_layout()
        panel_rect = self._world_to_screen_rect(
            layout, 0.0, 0.0, layout.panel_width_mm, layout.panel_height_mm
        )
        frame_rect = panel_rect.adjusted(-6.0, -6.0, 6.0, 6.0)
        # Мягкая тень под заготовкой
        for spread, alpha in ((10.0, 18), (6.0, 26), (3.0, 34)):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, alpha))
            painter.drawRoundedRect(
                frame_rect.adjusted(-spread, -spread + 2.0, spread, spread + 4.0),
                10.0,
                10.0,
            )

        painter.setPen(QPen(_GRID_BORDER_COLOR, 1.0))
        painter.setBrush(_GRID_BG_COLOR)
        painter.drawRoundedRect(frame_rect, 6.0, 6.0)

        for pl in layout.placements:
            self._paint_cell(painter, layout, pl)

        if layout.fiducials:
            self._paint_fiducials(painter, layout)

        if self.model.occupied_count > 0:
            self._paint_dimensions(painter, layout, frame_rect)

        if self.width() >= 380:
            self._paint_hint(painter)

        painter.end()

    def _paint_dot_grid(self, painter: QPainter) -> None:
        pen = QPen(_DOT_COLOR, 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        w = self.width()
        h = self.height()
        step = _DOT_SPACING_PX
        for y in range(step // 2, h, step):
            for x in range(step // 2, w, step):
                painter.drawPoint(x, y)

    def _paint_dimensions(
        self,
        painter: QPainter,
        layout: PanelLayout,
        frame_rect: QRectF,
    ) -> None:
        font = QFont(self.font())
        font.setPointSize(max(7, font.pointSize() - 1))
        painter.setFont(font)
        painter.setPen(_DIM_TEXT)
        metrics = painter.fontMetrics()

        w_label = f"{layout.panel_width_mm:.2f} мм"
        tw = metrics.horizontalAdvance(w_label)
        th = metrics.height()
        if frame_rect.bottom() + th + 8.0 < self.height():
            painter.drawText(
                QRectF(frame_rect.center().x() - tw / 2.0, frame_rect.bottom() + 6.0, tw, th),
                Qt.AlignmentFlag.AlignCenter,
                w_label,
            )

        h_label = f"{layout.panel_height_mm:.2f} мм"
        hw = metrics.horizontalAdvance(h_label)
        if frame_rect.left() - hw - 10.0 > 2.0:
            painter.save()
            painter.translate(frame_rect.left() - 12.0, frame_rect.center().y())
            painter.rotate(-90.0)
            painter.drawText(
                QRectF(-hw / 2.0, -th / 2.0, hw, th),
                Qt.AlignmentFlag.AlignCenter,
                h_label,
            )
            painter.restore()

    def _paint_hint(self, painter: QPainter) -> None:
        text = "ЛКМ: выбор / сдвиг  ·  ПКМ: поворот / разбить  ·  Колесо: зум"
        font = QFont(self.font())
        font.setPointSize(max(7, font.pointSize() - 1))
        painter.setFont(font)
        metrics = painter.fontMetrics()
        pw = metrics.horizontalAdvance(text) + 18.0
        ph = metrics.height() + 8.0
        rect = QRectF(self.width() - pw - 12.0, self.height() - ph - 10.0, pw, ph)
        painter.setPen(QPen(_HINT_BORDER, 1.0))
        painter.setBrush(_HINT_BG)
        painter.drawRoundedRect(rect, 6.0, 6.0)
        painter.setPen(_HINT_TEXT)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    def _paint_fiducials(self, painter: QPainter, layout: PanelLayout) -> None:
        mirror = (
            False
            if self.model.active_layer == LayerId.PROFILE
            else self.model.settings_for().mirror_x
        )
        radius_px = max(3.5, (FIDUCIAL_DIAMETER_MM / 2.0) * self._scale)
        ring_px = radius_px + 2.5
        cross_px = radius_px + 5.0
        ring_pen = QPen(QColor(59, 130, 246, 175), 1.0)
        cross_pen = QPen(QColor("#e6edf3"), 1.0)
        for fx, fy in layout.fiducials:
            disp_fx = (layout.panel_width_mm - fx) if mirror else fx
            sx = self._pan.x() + disp_fx * self._scale
            sy = self._pan.y() + (layout.panel_height_mm - fy) * self._scale
            center = QPointF(sx, sy)
            painter.setPen(ring_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(center, ring_px, ring_px)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(COPPER_COLOR)
            painter.drawEllipse(center, radius_px, radius_px)
            painter.setPen(cross_pen)
            painter.drawLine(QPointF(sx - cross_px, sy), QPointF(sx + cross_px, sy))
            painter.drawLine(QPointF(sx, sy - cross_px), QPointF(sx, sy + cross_px))

    def _paint_cell(self, painter: QPainter, layout: PanelLayout, pl: CellPlacement) -> None:
        active = self.model.active_layer
        is_profile = active == LayerId.PROFILE
        settings = self.model.settings_for(active)
        use_mirror = False if is_profile else settings.mirror_x
        use_negative = False if is_profile else settings.negative
        meta = LAYER_META[active]
        cell_rect = self._world_to_screen_rect(
            layout, pl.cell_x_mm, pl.cell_y_mm, pl.cell_w_mm, pl.cell_h_mm,
            mirror_x=use_mirror,
        )
        cell = pl.cell
        cid = pl.cell_id
        is_selected = cid in self.model.selected
        is_hovered = self._hovered == cid

        if cell.is_empty:
            painter.setBrush(_EMPTY_HOVER_FILL if is_hovered else _EMPTY_FILL)
            painter.setPen(QPen(_EMPTY_BORDER, 1.0, Qt.PenStyle.DashLine))
            painter.drawRoundedRect(cell_rect, 4.0, 4.0)
            if cell_rect.width() >= 36.0 and cell_rect.height() >= 24.0:
                font = QFont(self.font())
                font.setPointSize(max(7, min(11, int(cell_rect.height() / 6))))
                painter.setFont(font)
                painter.setPen(_EMPTY_TEXT)
                painter.drawText(
                    cell_rect,
                    Qt.AlignmentFlag.AlignCenter,
                    format_cell_label(cid, separator=","),
                )
        else:
            painter.setBrush(QColor("#181e26"))
            painter.setPen(QPen(_OCCUPIED_BORDER, 1.0))
            painter.drawRoundedRect(cell_rect, 3.0, 3.0)

            layer_src = cell.layer(active)
            auto_rect = is_profile and layer_src is None and self.model.export_profile
            content_rect = self._world_to_screen_rect(
                layout,
                pl.content_x_mm,
                pl.content_y_mm,
                pl.content_w_mm,
                pl.content_h_mm,
                mirror_x=use_mirror,
            )
            if layer_src is None and cell.drill is None and not auto_rect:
                if cell_rect.width() >= 48.0 and cell_rect.height() >= 26.0:
                    font = QFont(self.font())
                    font.setPointSize(max(7, min(10, int(cell_rect.height() / 7))))
                    painter.setFont(font)
                    painter.setPen(_EMPTY_TEXT)
                    painter.drawText(cell_rect, Qt.AlignmentFlag.AlignCenter, "нет слоя")
            else:
                if layer_src is not None or cell.drill is not None:
                    image = self.renderer.render(
                        layer_src,
                        drill=cell.drill,
                        ref_origin_x_mm=cell.origin_x_mm,
                        ref_origin_y_mm=cell.origin_y_mm,
                        ref_width_mm=cell.raw_width_mm,
                        ref_height_mm=cell.raw_height_mm,
                        layer_color=QColor(meta.color_hex),
                        mirror_x=use_mirror,
                        negative=use_negative,
                        rotation_deg=cell.rotation_deg,
                        min_stroke_px=5.0 if is_profile else 0.0,
                    )
                    painter.drawImage(content_rect, image)
                if auto_rect:
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.setPen(QPen(QColor(meta.color_hex), 1.8, Qt.PenStyle.DashLine))
                    painter.drawRect(content_rect)

            flags: list[str] = []
            if auto_rect:
                flags.append("АВТО")
            if cell.drill is not None:
                flags.append("СВ")
            if cell.rotation_deg != 0:
                flags.append(f"{cell.rotation_deg}°")
            if use_negative and layer_src is not None:
                flags.append("НЕГ")
            if use_mirror:
                flags.append("ЗЕРК")
            if flags and cell_rect.width() >= 48.0 and cell_rect.height() >= 28.0:
                badge = " · ".join(flags)
                font = QFont(self.font())
                font.setPointSize(8)
                font.setBold(True)
                painter.setFont(font)
                metrics = painter.fontMetrics()
                bw = metrics.horizontalAdvance(badge) + 12.0
                bh = metrics.height() + 4.0
                brect = QRectF(cell_rect.left() + 5.0, cell_rect.top() + 5.0, bw, bh)
                painter.setPen(QPen(_BADGE_BORDER, 1.0))
                painter.setBrush(_BADGE_BG)
                painter.drawRoundedRect(brect, 4.0, 4.0)
                painter.setPen(_BADGE_TEXT)
                painter.drawText(brect, Qt.AlignmentFlag.AlignCenter, badge)

        if is_selected:
            painter.setBrush(_SELECT_FILL)
            painter.setPen(QPen(_SELECT_BORDER, 2.0))
            painter.drawRoundedRect(cell_rect, 4.0, 4.0)
        elif is_hovered:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(_HOVER_BORDER, 1.5))
            painter.drawRoundedRect(cell_rect, 4.0, 4.0)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        if event.button() == Qt.MouseButton.LeftButton:
            self._lmb_pressed = True
            self._lmb_press_pos = pos
            self._lmb_last_pos = pos
            self._lmb_dragging = False
            event.accept()
            return
        if event.button() == Qt.MouseButton.MiddleButton:
            self._panning = True
            self._pan_last = pos
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        if self._lmb_pressed:
            if not self._lmb_dragging:
                diff = pos - self._lmb_press_pos
                if (diff.x() * diff.x() + diff.y() * diff.y()) ** 0.5 > _DRAG_PAN_THRESHOLD_PX:
                    self._lmb_dragging = True
                    self.setCursor(Qt.CursorShape.ClosedHandCursor)
            if self._lmb_dragging:
                delta = pos - self._lmb_last_pos
                self._lmb_last_pos = pos
                self._pan += delta
                self._user_adjusted_view = True
                self.update()
                event.accept()
                return
            self._lmb_last_pos = pos

        if self._panning:
            delta = pos - self._pan_last
            self._pan_last = pos
            self._pan += delta
            self._user_adjusted_view = True
            self.update()
            event.accept()
            return

        hit = self._cell_at_pos(pos)
        if hit != self._hovered:
            self._hovered = hit
            self.cell_hovered.emit(hit)
            self.update()

        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._lmb_pressed:
            was_dragging = self._lmb_dragging
            self._lmb_pressed = False
            self._lmb_dragging = False
            if was_dragging:
                self.unsetCursor()
            else:
                hit = self._cell_at_pos(event.position())
                if hit is not None:
                    self.model.toggle_select_id(hit)
                    self.selection_changed.emit()
                    self.update()
            event.accept()
            return
        if event.button() == Qt.MouseButton.MiddleButton and self._panning:
            self._panning = False
            self.unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        pos = QPointF(event.pos())
        hit = self._cell_at_pos(pos)
        if hit is None:
            event.ignore()
            return

        menu = QMenu(self)
        rot_cw = None
        rot_ccw = None
        if not self.model.cell_at_id(hit).is_empty:
            rot_cw = menu.addAction("Повернуть 90° ↻")
            rot_ccw = menu.addAction("Повернуть 90° ↺")
            menu.addSeparator()
        split_h = menu.addAction("Разбить: верх / низ")
        split_v = menu.addAction("Разбить: лево | право")
        _, _, path = parse_cell_id(hit)
        merge_act = None
        if path:
            menu.addSeparator()
            merge_act = menu.addAction("Объединить")

        chosen = menu.exec(event.globalPos())
        if chosen is None:
            return
        if rot_cw is not None and chosen is rot_cw:
            self.model.rotate_cell(hit, 90)
        elif rot_ccw is not None and chosen is rot_ccw:
            self.model.rotate_cell(hit, -90)
        elif chosen is split_h:
            self.model.split_cell(hit, "horizontal")
        elif chosen is split_v:
            self.model.split_cell(hit, "vertical")
        elif merge_act is not None and chosen is merge_act:
            self.model.merge_cell(hit)
        else:
            return

        self._hovered = None
        self.cell_hovered.emit(None)
        self.layout_changed.emit()
        event.accept()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self._cell_at_pos(event.position())
            if hit is None:
                self.fit_view()
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y()
        if delta == 0:
            super().wheelEvent(event)
            return
        factor = 1.15 if delta > 0 else 1.0 / 1.15
        new_scale = max(_MIN_ZOOM, min(_MAX_ZOOM, self._scale * factor))
        if abs(new_scale - self._scale) < 1e-9:
            return
        cursor = event.position()
        ratio = new_scale / self._scale
        self._pan = cursor - (cursor - self._pan) * ratio
        self._scale = new_scale
        self._user_adjusted_view = True
        self.update()
        event.accept()

    def leaveEvent(self, event: object) -> None:
        del event
        if self._hovered is not None:
            self._hovered = None
            self.cell_hovered.emit(None)
            self.update()
