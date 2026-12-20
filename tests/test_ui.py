"""Offscreen UI-тесты главного окна и рабочего поля."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from gerbonara import GerberFile
from gerbonara import graphic_objects as go
from gerbonara.utils import MM
from PySide6.QtCore import QPoint, Qt
from pytestqt.qtbot import QtBot

from panelizer.gerber_io import GerberSource
from panelizer.render import CellRenderer
from panelizer.ui.main_window import MainWindow
from version import VERSION

ROOT = Path(__file__).resolve().parent.parent
SAMPLE_SMALL = ROOT / "samples" / "DipTrace" / "1 - Верхний.gbr"
SAMPLE_MACRO = (
    ROOT
    / "samples"
    / "Altium"
    / "HLDI_G431RxT6_CH334R_EXT_Ldrw_Copper_Signal_Top.gbr"
)


def test_window_title_and_icon(qtbot: QtBot) -> None:
    win = MainWindow()
    qtbot.addWidget(win)
    assert VERSION in win.windowTitle()
    assert not win.windowIcon().isNull()
    assert not win.export_btn.isEnabled()
    assert "Размер панели: —" in win.size_label.text()


def test_grid_controls_and_cell_toggle_and_export(qtbot: QtBot, tmp_path: Path) -> None:
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(900, 700)
    win.show()
    qtbot.waitExposed(win)

    win.rows_spin.setValue(2)
    win.cols_spin.setValue(3)
    win.gap_x_spin.setValue(3.0)
    win.gap_y_spin.setValue(4.0)
    assert win.model.rows == 2
    assert win.model.cols == 3
    assert win.model.gap_x_mm == 3.0
    assert win.model.gap_y_mm == 4.0

    # Клик ЛКМ по ячейке (0, 0) переключает выделение без Ctrl
    rect = win.canvas.cell_screen_rect(0, 0)
    assert rect is not None
    center = QPoint(int(rect.center().x()), int(rect.center().y()))
    qtbot.mouseClick(win.canvas, Qt.MouseButton.LeftButton, pos=center)
    assert (0, 0) in win.model.selected
    assert "Выбрано: 1" in win.counts_label.text()

    # Загружаем файл в (0, 0)
    assert win.load_gerber_into_selected(SAMPLE_SMALL) is True
    assert win.export_btn.isEnabled()
    assert "Занято: 1 / 6" in win.counts_label.text()

    # Повторный клик снимает выделение с (0, 0)
    qtbot.mouseClick(win.canvas, Qt.MouseButton.LeftButton, pos=center)
    assert (0, 0) not in win.model.selected

    # Выбираем (0, 1) и применяем негатив с отступом и зеркалом
    rect2 = win.canvas.cell_screen_rect(0, 1)
    assert rect2 is not None
    c2 = QPoint(int(rect2.center().x()), int(rect2.center().y()))
    qtbot.mouseClick(win.canvas, Qt.MouseButton.LeftButton, pos=c2)
    assert win.load_gerber_into_selected(SAMPLE_MACRO) is True

    win.negative_cb.setChecked(True)
    assert win.neg_margin_spin.isEnabled()
    win.neg_margin_spin.setValue(1.5)
    win.mirror_cb.setChecked(True)
    qtbot.mouseClick(win.apply_btn, Qt.MouseButton.LeftButton)

    cell = win.model.cell_at(0, 1)
    assert cell.negative is True
    assert cell.negative_margin_mm == 1.5
    assert cell.mirror_x is True

    # Статус содержит точный итоговый размер панели в мм
    layout = win.model.compute_export_layout()
    expected_text = f"{layout.panel_width_mm:.2f} × {layout.panel_height_mm:.2f} мм"
    assert expected_text in win.size_label.text()

    # Рендеринг холста не падает (выполняется реальный paintEvent)
    win.canvas.repaint()

    # Экспорт панели
    out_file = tmp_path / "ui_panel.gbr"
    assert win.export_panel_to_file(out_file) is True
    assert out_file.exists()
    bb = GerberFile.open(str(out_file)).bounding_box(unit=MM)
    assert bb is not None
    assert abs((bb[1][0] - bb[0][0]) - layout.panel_width_mm) < 0.05
    assert abs((bb[1][1] - bb[0][1]) - layout.panel_height_mm) < 0.05

    # Очистка выбранной ячейки
    qtbot.mouseClick(win.clear_btn, Qt.MouseButton.LeftButton)
    assert win.model.cell_at(0, 1).is_empty
    assert "Занято: 1 / 6" in win.counts_label.text()

    # Выбрать все / Снять выбор
    qtbot.mouseClick(win.select_all_btn, Qt.MouseButton.LeftButton)
    assert len(win.model.selected) == 6
    qtbot.mouseClick(win.deselect_btn, Qt.MouseButton.LeftButton)
    assert len(win.model.selected) == 0


def test_render_arc_region_with_none_sentinel() -> None:
    reg = go.Region(
        outline=[(1.0, 0.0), (5.0, 0.0), (3.0, 2.0)],
        arc_centers=[(False, (3.0, 0.0)), None, (None, (None, None))],
        polarity_dark=True,
        unit=MM,
    )
    src = GerberSource(
        path=Path("mem_arc_region.gbr"),
        name="mem_arc_region.gbr",
        gerber=GerberFile(objects=[reg], import_settings=None),
        width_mm=6.0,
        height_mm=3.0,
    )
    renderer = CellRenderer()
    img_norm = renderer.render(
        src, mirror_x=False, negative=False, negative_margin_mm=0.0, max_px=128
    )
    img_neg = renderer.render(
        src, mirror_x=True, negative=True, negative_margin_mm=1.0, max_px=128
    )
    assert not img_norm.isNull()
    assert not img_neg.isNull()


def test_main_smoke_exits_zero() -> None:
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    completed = subprocess.run(
        [sys.executable, str(ROOT / "main.py"), "--smoke"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
