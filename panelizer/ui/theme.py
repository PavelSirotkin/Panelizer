"""Единая тёмная CAD/CAM-тема оформления Panelizer."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPalette, QPen, QPolygonF
from PySide6.QtWidgets import (
    QApplication,
    QProxyStyle,
    QStyle,
    QStyleFactory,
    QStyleOption,
    QWidget,
)

__all__ = [
    "DARK",
    "ThemeColors",
    "apply_theme",
    "build_palette",
    "build_stylesheet",
    "set_dark_title",
]


@dataclass(frozen=True, slots=True)
class ThemeColors:
    """Цветовые токены интерфейса."""

    surface: str = "#12161b"
    canvas_bg: str = "#13171d"
    card: str = "#1a2028"
    control: str = "#222a34"
    control_hover: str = "#2a3441"
    control_pressed: str = "#1e252f"
    border: str = "#2d3643"
    border_hover: str = "#445164"
    text: str = "#e6edf3"
    muted: str = "#8b95a5"
    field_label: str = "#9aa4b2"
    accent: str = "#3b82f6"
    accent_hover: str = "#4f92ff"
    accent_pressed: str = "#2563eb"
    accent_tint: str = "#1d2c44"
    danger_border: str = "#dc4c4c"
    danger_bg: str = "#331c20"
    ok: str = "#3fb950"
    disabled_text: str = "#5c6674"
    disabled_bg: str = "#171c23"
    disabled_border: str = "#252c36"


DARK = ThemeColors()

_DWM_DARK_TITLE = (20, 19)
_TITLED_WINDOWS = (Qt.WindowType.Window, Qt.WindowType.Dialog)


class _ModernProxyStyle(QProxyStyle):
    """Отрисовка аккуратных скруглённых чекбоксов поверх стиля Fusion."""

    def __init__(self, colors: ThemeColors = DARK) -> None:
        base = QStyleFactory.create("Fusion")
        super().__init__(base)
        self._colors = colors

    def drawPrimitive(
        self,
        element: QStyle.PrimitiveElement,
        option: QStyleOption,
        painter: QPainter,
        widget: QWidget | None = None,
    ) -> None:
        if element == QStyle.PrimitiveElement.PE_IndicatorCheckBox:
            self._draw_checkbox(option, painter)
            return
        if element == QStyle.PrimitiveElement.PE_IndicatorRadioButton:
            self._draw_radio(option, painter)
            return
        if element in (
            QStyle.PrimitiveElement.PE_IndicatorSpinUp,
            QStyle.PrimitiveElement.PE_IndicatorSpinDown,
        ):
            self._draw_spin_arrow(
                option,
                painter,
                up=element == QStyle.PrimitiveElement.PE_IndicatorSpinUp,
            )
            return
        super().drawPrimitive(element, option, painter, widget)

    def _draw_spin_arrow(self, option: Any, painter: QPainter, *, up: bool) -> None:
        c = self._colors
        state = option.state
        enabled = bool(state & QStyle.StateFlag.State_Enabled)
        hovered = bool(state & QStyle.StateFlag.State_MouseOver)
        if not enabled:
            color = c.disabled_text
        elif hovered:
            color = c.text
        else:
            color = c.muted
        rect = QRectF(option.rect)
        cx = rect.center().x()
        cy = rect.center().y()
        half_w = min(3.5, rect.width() * 0.28)
        half_h = min(2.0, rect.height() * 0.22)
        if up:
            poly = QPolygonF(
                [
                    QPointF(cx - half_w, cy + half_h),
                    QPointF(cx + half_w, cy + half_h),
                    QPointF(cx, cy - half_h),
                ]
            )
        else:
            poly = QPolygonF(
                [
                    QPointF(cx - half_w, cy - half_h),
                    QPointF(cx + half_w, cy - half_h),
                    QPointF(cx, cy + half_h),
                ]
            )
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        painter.drawPolygon(poly)
        painter.restore()

    def _draw_radio(self, option: Any, painter: QPainter) -> None:
        c = self._colors
        state = option.state
        enabled = bool(state & QStyle.StateFlag.State_Enabled)
        checked = bool(state & QStyle.StateFlag.State_On)
        hovered = bool(state & QStyle.StateFlag.State_MouseOver)

        if not enabled:
            border = c.disabled_border
            fill = c.disabled_bg
        elif checked:
            border = c.accent_hover if hovered else c.accent
            fill = c.control
        else:
            border = c.accent if hovered else c.border_hover
            fill = c.control_hover if hovered else c.control

        rect = QRectF(option.rect).adjusted(1.5, 1.5, -1.5, -1.5)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(QColor(border), 1.5))
        painter.setBrush(QColor(fill))
        painter.drawEllipse(rect)
        if checked:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(c.accent if enabled else c.disabled_text))
            painter.drawEllipse(rect.adjusted(3.5, 3.5, -3.5, -3.5))
        painter.restore()

    def _draw_checkbox(self, option: Any, painter: QPainter) -> None:
        c = self._colors
        state = option.state
        enabled = bool(state & QStyle.StateFlag.State_Enabled)
        checked = bool(state & QStyle.StateFlag.State_On)
        hovered = bool(state & QStyle.StateFlag.State_MouseOver)

        if not enabled:
            fill = c.disabled_bg
            border = c.disabled_border
            mark = c.disabled_text
        elif checked:
            fill = c.accent_hover if hovered else c.accent
            border = fill
            mark = "#ffffff"
        else:
            fill = c.control_hover if hovered else c.control
            border = c.accent if hovered else c.border_hover
            mark = "#ffffff"

        rect = QRectF(option.rect).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(QColor(border), 1.2))
        painter.setBrush(QColor(fill))
        painter.drawRoundedRect(rect, 4.0, 4.0)

        if checked:
            pen = QPen(QColor(mark), 2.0)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
            painter.drawPolyline(
                [
                    QPointF(x + w * 0.22, y + h * 0.53),
                    QPointF(x + w * 0.43, y + h * 0.74),
                    QPointF(x + w * 0.79, y + h * 0.28),
                ]
            )
        painter.restore()


def set_dark_title(hwnd: int) -> bool:
    """Попросить Windows DWM включить тёмную строку заголовка окна."""
    if sys.platform != "win32":
        return False
    try:
        value = ctypes.c_int(1)
        dwmapi = ctypes.windll.dwmapi
        for attr in _DWM_DARK_TITLE:
            code = dwmapi.DwmSetWindowAttribute(
                wintypes.HWND(hwnd),
                attr,
                ctypes.byref(value),
                ctypes.sizeof(value),
            )
            if code == 0:
                return True
    except Exception:
        return False
    return False


class _DarkTitleFilter(QObject):
    """Применяет тёмный заголовок к каждому новому окну и диалогу."""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            event.type() == QEvent.Type.Show
            and isinstance(watched, QWidget)
            and watched.windowType() in _TITLED_WINDOWS
        ):
            set_dark_title(int(watched.winId()))
        return False


def build_palette(colors: ThemeColors = DARK) -> QPalette:
    """Полная палитра Qt для тёмной CAD-темы."""
    c = colors
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(c.surface))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(c.text))
    pal.setColor(QPalette.ColorRole.Base, QColor(c.control))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(c.card))
    pal.setColor(QPalette.ColorRole.Text, QColor(c.text))
    pal.setColor(QPalette.ColorRole.Button, QColor(c.control))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(c.text))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(c.accent))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor(c.control))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor(c.text))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(c.muted))

    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
    ):
        pal.setColor(QPalette.ColorGroup.Disabled, role, QColor(c.disabled_text))
    return pal


def build_stylesheet(colors: ThemeColors = DARK) -> str:
    """Таблица стилей для всех виджетов приложения."""
    c = colors
    return f"""
QMainWindow, QDialog {{
    background-color: {c.surface};
    color: {c.text};
}}

QWidget {{
    color: {c.text};
}}

QFrame#canvasFrame {{
    background-color: {c.canvas_bg};
    border: 1px solid {c.border};
    border-radius: 10px;
}}

QFrame#statusBar {{
    background-color: {c.card};
    border: 1px solid {c.border};
    border-radius: 8px;
}}

QFrame#card {{
    background-color: {c.card};
    border: 1px solid {c.border};
    border-radius: 10px;
}}

QFrame#vDivider {{
    background-color: {c.border};
    border: none;
    max-width: 1px;
    min-width: 1px;
}}

QLabel {{
    background: transparent;
    border: none;
}}

QLabel#cardTitle {{
    color: {c.muted};
    font-size: 10px;
    font-weight: 700;
    letter-spacing: 0.8px;
}}

QLabel#fieldLabel {{
    color: {c.field_label};
}}

QLabel#sizeValue {{
    color: {c.text};
    font-weight: 600;
}}

QLabel#mutedStatus {{
    color: {c.muted};
}}

QPushButton {{
    background-color: {c.control};
    border: 1px solid {c.border};
    border-radius: 6px;
    padding: 4px 12px;
    min-height: 28px;
    color: {c.text};
}}
QPushButton:hover:enabled {{
    background-color: {c.control_hover};
    border-color: {c.border_hover};
}}
QPushButton:pressed:enabled {{
    background-color: {c.control_pressed};
}}
QPushButton:focus {{
    border-color: {c.accent};
}}
QPushButton:disabled {{
    background-color: {c.disabled_bg};
    border-color: {c.disabled_border};
    color: {c.disabled_text};
}}

QPushButton#secondaryAccent {{
    background-color: {c.accent_tint};
    border: 1px solid {c.accent};
    color: {c.text};
    font-weight: 600;
}}
QPushButton#secondaryAccent:hover:enabled {{
    background-color: #263c5e;
    border-color: {c.accent_hover};
}}
QPushButton#secondaryAccent:pressed:enabled {{
    background-color: #19283f;
}}

QPushButton#dangerButton:hover:enabled {{
    background-color: {c.danger_bg};
    border-color: {c.danger_border};
    color: #ffd5d5;
}}

QPushButton#primaryButton {{
    background-color: {c.accent};
    border: 1px solid {c.accent};
    border-radius: 8px;
    color: #ffffff;
    font-weight: 700;
    padding: 6px 16px;
    min-height: 40px;
}}
QPushButton#primaryButton:hover:enabled {{
    background-color: {c.accent_hover};
    border-color: {c.accent_hover};
}}
QPushButton#primaryButton:pressed:enabled {{
    background-color: {c.accent_pressed};
    border-color: {c.accent_pressed};
}}
QPushButton#primaryButton:disabled {{
    background-color: {c.disabled_bg};
    border-color: {c.disabled_border};
    color: {c.disabled_text};
}}

QSpinBox, QDoubleSpinBox {{
    background-color: {c.control};
    border: 1px solid {c.border};
    border-radius: 6px;
    padding: 2px 6px;
    min-height: 28px;
    color: {c.text};
    selection-background-color: {c.accent};
    selection-color: #ffffff;
}}
QSpinBox:hover:enabled, QDoubleSpinBox:hover:enabled {{
    border-color: {c.border_hover};
}}
QSpinBox:focus, QDoubleSpinBox:focus {{
    border-color: {c.accent};
}}
QSpinBox:disabled, QDoubleSpinBox:disabled {{
    background-color: {c.disabled_bg};
    border-color: {c.disabled_border};
    color: {c.disabled_text};
}}

QCheckBox {{
    spacing: 7px;
    color: {c.text};
}}
QCheckBox:disabled {{
    color: {c.disabled_text};
}}

QToolTip {{
    background-color: {c.control};
    border: 1px solid {c.border_hover};
    color: {c.text};
    padding: 5px 8px;
}}

QMenu {{
    background-color: {c.card};
    border: 1px solid {c.border_hover};
    border-radius: 8px;
    padding: 5px;
    color: {c.text};
}}
QMenu::item {{
    padding: 6px 14px;
    border-radius: 5px;
    background: transparent;
}}
QMenu::item:selected {{
    background-color: {c.accent};
    color: #ffffff;
}}
QMenu::item:disabled {{
    color: {c.disabled_text};
}}
QMenu::separator {{
    height: 1px;
    background-color: {c.border};
    margin: 4px 8px;
}}

QFrame#layerBar {{
    background-color: {c.card};
    border: 1px solid {c.border};
    border-radius: 8px;
}}

QRadioButton {{
    spacing: 6px;
    color: {c.muted};
    padding: 3px 8px;
    border-radius: 6px;
}}
QRadioButton:hover {{
    background-color: {c.control_hover};
    color: {c.text};
}}
QRadioButton:checked {{
    background-color: {c.accent_tint};
    color: {c.text};
    font-weight: 600;
}}

QComboBox {{
    background-color: {c.control};
    border: 1px solid {c.border};
    border-radius: 6px;
    padding: 3px 8px;
    min-height: 26px;
    color: {c.text};
}}
QComboBox:hover {{
    border-color: {c.border_hover};
}}
QComboBox:focus {{
    border-color: {c.accent};
}}
QComboBox QAbstractItemView {{
    background-color: {c.card};
    border: 1px solid {c.border_hover};
    selection-background-color: {c.accent};
    selection-color: #ffffff;
    color: {c.text};
}}

QScrollArea {{
    background: transparent;
}}
"""


_STYLE_REF: _ModernProxyStyle | None = None
_TITLE_FILTER_REF: _DarkTitleFilter | None = None
_BASE_POINT_SIZE: int | None = None


def apply_theme(app: QApplication, colors: ThemeColors = DARK) -> None:
    """Наложить тёмную CAD-тему на приложение (безопасно вызывать повторно)."""
    global _STYLE_REF, _TITLE_FILTER_REF, _BASE_POINT_SIZE

    if _STYLE_REF is None:
        _STYLE_REF = _ModernProxyStyle(colors)
    app.setStyle(_STYLE_REF)

    if sys.platform == "win32" and _TITLE_FILTER_REF is None:
        _TITLE_FILTER_REF = _DarkTitleFilter()
        app.installEventFilter(_TITLE_FILTER_REF)

    app.setPalette(build_palette(colors))
    app.setStyleSheet(build_stylesheet(colors))

    font = QFont(app.font())
    if _BASE_POINT_SIZE is None:
        _BASE_POINT_SIZE = font.pointSize()
    if _BASE_POINT_SIZE > 0:
        font.setPointSize(_BASE_POINT_SIZE)
    app.setFont(font)
