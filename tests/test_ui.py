"""Offscreen UI-тесты главного окна и рабочего поля."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from gerbonara import GerberFile
from gerbonara import graphic_objects as go
from gerbonara.utils import MM
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QWheelEvent
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
from pytestqt.qtbot import QtBot

from panelizer.gerber_io import FIDUCIAL_MARGIN_MM, GerberSource
from panelizer.render import CellRenderer
from panelizer.ui.main_window import MainWindow
from panelizer.ui.theme import apply_theme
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

    # Клик ЛКМ по ячейке (0, 0) переключает выделение без Ctrl (вкл/выкл)
    rect = win.canvas.cell_screen_rect(0, 0)
    assert rect is not None
    center = QPoint(int(rect.center().x()), int(rect.center().y()))
    qtbot.mouseClick(win.canvas, Qt.MouseButton.LeftButton, pos=center)
    assert (0, 0) in win.model.selected
    assert "Выбрано: 1" in win.counts_label.text()
    qtbot.mouseClick(win.canvas, Qt.MouseButton.LeftButton, pos=center)
    assert (0, 0) not in win.model.selected
    qtbot.mouseClick(win.canvas, Qt.MouseButton.LeftButton, pos=center)
    assert (0, 0) in win.model.selected

    # Загружаем файл в (0, 0) — выделение должно автоматически сняться
    assert win.load_gerber_into_selected(SAMPLE_SMALL) is True
    assert win.export_btn.isEnabled()
    assert "Занято: 1 / 6" in win.counts_label.text()
    assert win.model.selected == set()
    assert "Выбрано: 0" in win.counts_label.text()

    # Выбираем (0, 1), загружаем файл (выделение снимается), снова выбираем и применяем флаги
    rect2 = win.canvas.cell_screen_rect(0, 1)
    assert rect2 is not None
    c2 = QPoint(int(rect2.center().x()), int(rect2.center().y()))
    qtbot.mouseClick(win.canvas, Qt.MouseButton.LeftButton, pos=c2)
    assert win.load_gerber_into_selected(SAMPLE_MACRO) is True
    assert win.model.selected == set()

    rect2_after = win.canvas.cell_screen_rect(0, 1)
    assert rect2_after is not None
    c2_after = QPoint(int(rect2_after.center().x()), int(rect2_after.center().y()))
    qtbot.mouseClick(win.canvas, Qt.MouseButton.LeftButton, pos=c2_after)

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


def test_resize_keeps_grid_centered(qtbot: QtBot) -> None:
    win = MainWindow()
    qtbot.addWidget(win)
    base_w = max(900, win.minimumSizeHint().width())
    win.resize(base_w, 600)
    win.show()
    qtbot.waitExposed(win)

    for w, h in ((base_w + 400, 900), (base_w, 600), (base_w + 250, 750)):
        win.resize(w, h)
        qtbot.wait(20)
        rect = win.canvas.panel_screen_rect()
        assert abs(rect.center().x() - win.canvas.width() / 2.0) <= 2.0
        assert abs(rect.center().y() - win.canvas.height() / 2.0) <= 2.0

    # При ручном зуме центр панели тоже следует за изменением размеров виджета.
    canvas = win.canvas
    center_pt = QPointF(canvas.width() / 2.0, canvas.height() / 2.0)
    wheel = QWheelEvent(
        center_pt,
        center_pt,
        QPoint(0, 0),
        QPoint(0, 120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    canvas.wheelEvent(wheel)
    assert canvas._user_adjusted_view is True
    scale_before = canvas._scale
    old_w = canvas.width()
    old_h = canvas.height()

    win.resize(base_w + 550, 950)
    qtbot.wait(20)
    assert canvas.width() != old_w
    assert canvas.height() != old_h
    assert canvas._scale == scale_before
    rect_zoomed = canvas.panel_screen_rect()
    assert abs(rect_zoomed.center().x() - canvas.width() / 2.0) <= 2.0
    assert abs(rect_zoomed.center().y() - canvas.height() / 2.0) <= 2.0


def test_auto_fiducials_checkbox_and_excellon_export(qtbot: QtBot, tmp_path: Path) -> None:
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(900, 700)
    win.show()
    qtbot.waitExposed(win)

    win.model.set_selected(0, 0, True)
    assert win.load_gerber_into_selected(SAMPLE_SMALL) is True
    base_layout = win.model.compute_export_layout()

    win.fiducials_cb.setChecked(True)
    assert win.model.auto_fiducials is True
    fid_layout = win.model.compute_export_layout()
    exp_w = base_layout.panel_width_mm + 2.0 * FIDUCIAL_MARGIN_MM
    exp_h = base_layout.panel_height_mm + 2.0 * FIDUCIAL_MARGIN_MM
    assert fid_layout.panel_width_mm == exp_w
    assert fid_layout.panel_height_mm == exp_h
    assert f"{exp_w:.2f} × {exp_h:.2f} мм" in win.size_label.text()

    win.canvas.repaint()

    # Без галочки «Сверловка» создаётся только .gbr (без .drl), даже при включённых автореперах
    out_gbr_only = tmp_path / "panel_auto_only.gbr"
    assert win.export_panel_to_file(out_gbr_only) is True
    assert out_gbr_only.exists()
    assert not out_gbr_only.with_suffix(".drl").exists()

    # С галочкой «Сверловка» создаются оба файла: .gbr и .drl (с координатами реперов)
    win.drill_cb.setChecked(True)
    out_gbr = tmp_path / "panel_auto.gbr"
    assert win.export_panel_to_file(out_gbr) is True
    assert out_gbr.exists()
    assert out_gbr.with_suffix(".drl").exists()
    assert "panel_auto.drl" in win.hover_label.text()


def test_theme_applies_cleanly_without_font_drift(qtbot: QtBot) -> None:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    apply_theme(app)
    size_first = app.font().pointSize()
    apply_theme(app)
    size_second = app.font().pointSize()
    assert size_second == size_first

    win = MainWindow()
    qtbot.addWidget(win)
    win.model.set_selected(0, 0, True)
    assert win.load_gerber_into_selected(SAMPLE_SMALL) is True
    win.fiducials_cb.setChecked(True)
    win.resize(1120, 760)
    win.show()
    qtbot.waitExposed(win)
    win.canvas.repaint()
    pixmap = win.grab()
    assert not pixmap.isNull()


def test_simultaneous_gerber_and_excellon_load_and_export(
    qtbot: QtBot, tmp_path: Path
) -> None:
    board_gbr = ROOT / "samples" / "Altium" / "Board_Copper_Signal_Top.gbr"
    board_drl = ROOT / "samples" / "Altium" / "Board-RoundHoles.TXT"

    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1120, 760)
    win.show()
    qtbot.waitExposed(win)

    assert win.drill_cb.isChecked() is False
    win.model.set_selected(0, 0, True)
    assert win.load_files_into_selected([board_drl, board_gbr]) is True

    # Автовыбор «Сверловка» и автоснятие выделения после загрузки
    assert win.drill_cb.isChecked() is True
    assert win.model.export_drill is True
    assert win.model.selected == set()

    cell = win.model.cell_at(0, 0)
    assert cell.source is not None
    assert cell.drill is not None

    win._on_cell_hovered((0, 0))
    assert "Board_Copper_Signal_Top.gbr" in win.hover_label.text()
    assert "Board-RoundHoles.TXT" in win.hover_label.text()
    assert "136 отв." in win.hover_label.text()

    win.canvas.repaint()

    out_gbr = tmp_path / "combo.gbr"
    assert win.export_panel_to_file(out_gbr) is True
    assert out_gbr.exists()
    assert out_gbr.with_suffix(".drl").exists()
    assert "combo.drl" in win.hover_label.text()

    # Если снять «Сверловка» (и «Автореперы» выключены) — .drl не создаётся
    win.drill_cb.setChecked(False)
    out_only = tmp_path / "only_gbr.gbr"
    assert win.export_panel_to_file(out_only) is True
    assert out_only.exists()
    assert not out_only.with_suffix(".drl").exists()


def test_export_warns_when_drill_enabled_without_loaded_excellon(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    win = MainWindow()
    qtbot.addWidget(win)
    win.model.set_selected(0, 0, True)
    assert win.load_gerber_into_selected(SAMPLE_SMALL) is True
    win.drill_cb.setChecked(True)

    warnings_seen: list[str] = []
    save_calls: list[str] = []

    def fake_warning(
        _parent: object, _title: str, text: str, *_args: object
    ) -> QMessageBox.StandardButton:
        warnings_seen.append(text)
        return fake_warning_reply

    def fake_save(*_args: object, **_kwargs: object) -> tuple[str, str]:
        save_calls.append(str(target_path))
        return str(target_path), "Файлы Gerber (*.gbr)"

    monkeypatch.setattr(QMessageBox, "warning", fake_warning)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", fake_save)

    # 1. Нет сверловки, нет автореперов, пользователь жмёт «Нет» -> диалог сохранения не открыт
    fake_warning_reply = QMessageBox.StandardButton.No
    target_path = tmp_path / "cancel.gbr"
    win._on_export_panel()
    assert len(warnings_seen) == 1
    assert "Файл сверловки создан не будет" in warnings_seen[-1]
    assert save_calls == []
    assert not target_path.exists()

    # 2. Нет сверловки, нет автореперов, пользователь жмёт «Да» -> сохранён только .gbr
    fake_warning_reply = QMessageBox.StandardButton.Yes
    target_path = tmp_path / "only_gbr.gbr"
    win._on_export_panel()
    assert len(warnings_seen) == 2
    assert len(save_calls) == 1
    assert target_path.exists()
    assert not target_path.with_suffix(".drl").exists()

    # 3. Нет сверловки, но включены автореперы -> предупреждение про «только автореперы»
    win.fiducials_cb.setChecked(True)
    target_path = tmp_path / "fids_only.gbr"
    win._on_export_panel()
    assert len(warnings_seen) == 3
    assert "только автореперы" in warnings_seen[-1]
    assert target_path.exists()
    assert target_path.with_suffix(".drl").exists()

    # 4. Загружена сверловка -> предупреждение не показывается
    board_drl = ROOT / "samples" / "Altium" / "Board-RoundHoles.TXT"
    win.model.set_selected(0, 0, True)
    assert win.load_files_into_selected([board_drl]) is True
    target_path = tmp_path / "with_drill.gbr"
    win._on_export_panel()
    assert len(warnings_seen) == 3
    assert target_path.exists()
    assert target_path.with_suffix(".drl").exists()


def test_lmb_drag_pans_without_toggling_selection(qtbot: QtBot) -> None:
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1120, 760)
    win.show()
    qtbot.waitExposed(win)

    canvas = win.canvas
    rect = canvas.cell_screen_rect(0, 0)
    assert rect is not None
    start = rect.center()
    end = QPointF(start.x() + 60.0, start.y() + 40.0)
    pan_before = QPointF(canvas._pan)

    press = QMouseEvent(
        QEvent.Type.MouseButtonPress, start, start, Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    )
    move = QMouseEvent(
        QEvent.Type.MouseMove, end, end, Qt.MouseButton.NoButton,
        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    )
    release = QMouseEvent(
        QEvent.Type.MouseButtonRelease, end, end, Qt.MouseButton.LeftButton,
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
    )
    canvas.mousePressEvent(press)
    canvas.mouseMoveEvent(move)
    canvas.mouseReleaseEvent(release)

    assert canvas._user_adjusted_view is True
    assert abs((canvas._pan.x() - pan_before.x()) - 60.0) <= 1.0
    assert abs((canvas._pan.y() - pan_before.y()) - 40.0) <= 1.0
    assert win.model.selected == set()


def test_split_and_merge_subcells_in_ui(qtbot: QtBot) -> None:
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1120, 760)
    win.show()
    qtbot.waitExposed(win)

    top_id, bot_id = win.model.split_cell((0, 1), "horizontal")
    win.canvas.layout_changed.emit()
    assert "Занято: 0 / 5" in win.counts_label.text()

    r_top = win.canvas.cell_screen_rect(0, 1, (0,))
    r_bot = win.canvas.cell_screen_rect(0, 1, (1,))
    assert r_top is not None and r_bot is not None
    assert r_top.center().y() < r_bot.center().y()

    pt_top = QPoint(int(r_top.center().x()), int(r_top.center().y()))
    qtbot.mouseClick(win.canvas, Qt.MouseButton.LeftButton, pos=pt_top)
    assert top_id in win.model.selected
    assert win.load_gerber_into_selected(SAMPLE_SMALL) is True
    assert win.model.selected == set()

    win._on_cell_hovered(top_id)
    assert "1, 2·1" in win.hover_label.text()
    win.canvas.repaint()

    win.model.merge_cell(bot_id)
    win.canvas.layout_changed.emit()
    assert "Занято: 0 / 4" in win.counts_label.text()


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
