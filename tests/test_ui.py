"""Offscreen UI-тесты главного окна v0.2, полосы слоёв и диалога назначения."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from gerbonara import GerberFile
from gerbonara import apertures as ap
from gerbonara import graphic_objects as go
from gerbonara.utils import MM
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QWheelEvent
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QScrollArea
from pytestqt.qtbot import QtBot

from panelizer.gerber_io import FIDUCIAL_MARGIN_MM, GerberSource
from panelizer.layers import ALL_LAYERS, LayerId, detect_import_target
from panelizer.render import COPPER_COLOR, CellRenderer
from panelizer.ui.layer_dialog import LayerImportDialog
from panelizer.ui.main_window import MainWindow
from panelizer.ui.theme import apply_theme
from version import VERSION

ROOT = Path(__file__).resolve().parent.parent
MULTI = ROOT / "samples" / "Multi"
SAMPLE_SMALL = ROOT / "samples" / "DipTrace" / "1 - Верхний.gbr"


def test_window_title_version_and_controls(qtbot: QtBot) -> None:
    assert VERSION == "0.5"
    win = MainWindow()
    qtbot.addWidget(win)
    assert VERSION in win.windowTitle()
    assert not win.windowIcon().isNull()
    assert not win.export_btn.isEnabled()
    assert win.model.rows == 1
    assert win.model.cols == 1
    assert win.model.selected == {(0, 0)}
    assert hasattr(win, "rotate_btn")
    assert hasattr(win, "profile_cb")
    assert hasattr(win, "normalize_hatch_cb")
    assert win.normalize_hatch_cb.isChecked() is True
    assert win.model.normalize_hatch is True
    win.normalize_hatch_cb.setChecked(False)
    assert win.model.normalize_hatch is False
    win.normalize_hatch_cb.setChecked(True)
    assert win.model.normalize_hatch is True
    if QApplication.platformName() != "offscreen":
        assert win.minimumSizeHint().width() <= 1280
    assert len(win.layer_radios) == 7
    assert not hasattr(win, "neg_margin_spin")
    assert not hasattr(win, "apply_btn")
    assert "Размер панели: —" in win.size_label.text()


def test_layer_radio_switch_and_per_layer_flags(qtbot: QtBot) -> None:
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    qtbot.waitExposed(win)

    assert win.model.active_layer == LayerId.COPPER_TOP
    assert win.negative_cb.isChecked() is False
    assert win.mirror_cb.isChecked() is False

    # Включаем «Негатив» на маске верха и «Зеркально» на меди низа
    win.layer_radios[LayerId.MASK_TOP].setChecked(True)
    assert win.model.active_layer == LayerId.MASK_TOP
    win.negative_cb.setChecked(True)
    assert win.model.settings_for(LayerId.MASK_TOP).negative is True
    assert win.model.settings_for(LayerId.COPPER_TOP).negative is False

    win.layer_radios[LayerId.COPPER_BOT].setChecked(True)
    assert win.negative_cb.isChecked() is False
    win.mirror_cb.setChecked(True)
    assert win.model.settings_for(LayerId.COPPER_BOT).mirror_x is True
    assert win.model.settings_for(LayerId.MASK_TOP).mirror_x is False

    win.layer_radios[LayerId.MASK_TOP].setChecked(True)
    assert win.negative_cb.isChecked() is True
    assert win.mirror_cb.isChecked() is False


def test_layer_import_dialog_manual_override(qtbot: QtBot) -> None:
    files = sorted(p for p in MULTI.glob("Carriage*") if p.is_file())
    detected = [detect_import_target(p) for p in files]
    dlg = LayerImportDialog(detected)
    qtbot.addWidget(dlg)

    initial = dict(dlg.assignments())
    assert len(initial) == 5

    # Переназначим первый файл на «Шёлк верх»
    combo = dlg._combos[0]
    for i in range(combo.count()):
        if combo.itemData(i) == LayerId.SILK_TOP:
            combo.setCurrentIndex(i)
            break
    updated = dict(dlg.assignments())
    assert updated[files[0]] == LayerId.SILK_TOP


def test_layer_import_dialog_auto_sizes_for_long_filenames(qtbot: QtBot) -> None:
    files = sorted(p for p in MULTI.glob("Carriage*") if p.is_file())
    assert len(files) == 5
    detected = [detect_import_target(p) for p in files]
    dlg = LayerImportDialog(detected)
    qtbot.addWidget(dlg)
    dlg.show()
    qtbot.waitExposed(dlg)

    scroll = dlg.findChild(QScrollArea)
    assert scroll is not None
    inner = scroll.widget()
    assert inner is not None
    content_size = inner.sizeHint()

    screen = QApplication.primaryScreen()
    if screen is not None:
        avail = screen.availableGeometry()
        max_w = int(avail.width() * 0.85)
        max_h = int(avail.height() * 0.80)
    else:
        max_w, max_h = 1200, 760

    assert scroll.minimumWidth() >= min(content_size.width(), max_w - 40)
    assert scroll.minimumHeight() >= min(content_size.height(), max_h - 140)
    assert dlg.width() >= scroll.minimumWidth()
    assert dlg.width() <= max_w + 40
    assert dlg.height() <= max_h + 40


def test_loading_hldi_bundle_does_not_expand_window_width(qtbot: QtBot) -> None:
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1280, 780)
    win.show()
    qtbot.waitExposed(win)

    base_min_w = win.minimumSizeHint().width()
    base_w = win.width()

    hldi = sorted(p for p in MULTI.glob("HLDI*") if p.is_file())
    assert len(hldi) >= 5
    win.model.set_selected(0, 0, True)
    assert win.load_files_into_selected(hldi) is True

    assert win.minimumSizeHint().width() <= base_min_w + 10
    assert win.width() <= base_w + 10
    assert win.hover_label.toolTip() != ""


def test_grid_controls_multi_bundle_and_export(qtbot: QtBot, tmp_path: Path) -> None:
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1160, 780)
    win.show()
    qtbot.waitExposed(win)

    win.rows_spin.setValue(1)
    win.cols_spin.setValue(2)
    win.gap_x_spin.setValue(2.0)

    # Короткий клик ЛКМ снимает и снова выбирает ячейку (0, 0)
    win.model.clear_selection()
    rect = win.canvas.cell_screen_rect(0, 0)
    assert rect is not None
    pt = QPoint(int(rect.center().x()), int(rect.center().y()))
    qtbot.mouseClick(win.canvas, Qt.MouseButton.LeftButton, pos=pt)
    assert (0, 0) in win.model.selected

    # Загружаем полный комплект Carriage в (0, 0) -> выделение снимается, сверловка включается
    carriage = sorted(p for p in MULTI.glob("Carriage*") if p.is_file())
    assert win.load_files_into_selected(carriage) is True
    assert win.model.selected == set()
    assert win.drill_cb.isChecked() is True
    assert win.export_btn.isEnabled()
    assert "●" in win.layer_radios[LayerId.COPPER_TOP].text()
    assert "●" in win.layer_radios[LayerId.MASK_BOT].text()
    assert "○" in win.layer_radios[LayerId.SILK_TOP].text()

    # Переключение всех слоёв рендерится без ошибок
    for lid in ALL_LAYERS:
        win.layer_radios[lid].setChecked(True)
        win.canvas.repaint()

    # Наведение показывает загруженные слои и отверстия
    win._on_cell_hovered((0, 0))
    assert "Медь В" in win.hover_label.text()
    assert "Маска Н" in win.hover_label.text()
    assert "отв." in win.hover_label.text()

    # Экспорт комплекта (4 .gbr + 1 .drl; у Carriage слотов нет)
    win.fiducials_cb.setChecked(True)
    assert win.export_panel_to_file(tmp_path / "panel") is True
    for suffix in ("copper_top", "copper_bot", "mask_top", "mask_bot"):
        gbr = tmp_path / f"panel_{suffix}.gbr"
        assert gbr.exists()
        assert GerberFile.open(str(gbr)).bounding_box(unit=MM) is not None
    assert (tmp_path / "panel.drl").exists()
    assert not (tmp_path / "panel_slots.drl").exists()


def test_rotate_button_shortcut_and_render(qtbot: QtBot) -> None:
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1160, 780)
    win.show()
    qtbot.waitExposed(win)

    carriage = sorted(p for p in MULTI.glob("Carriage*") if p.is_file())
    assert win.load_files_into_selected(carriage) is True
    orig_w = win.model.cell_at(0, 0).effective_width_mm
    orig_h = win.model.cell_at(0, 0).effective_height_mm

    win.model.set_selected(0, 0, True)
    win.rotate_btn.click()
    assert win.model.cell_at(0, 0).rotation_deg == 90
    assert win.model.cell_at(0, 0).effective_width_mm == pytest.approx(orig_h)
    assert win.model.cell_at(0, 0).effective_height_mm == pytest.approx(orig_w)
    win._on_cell_hovered((0, 0))
    assert "↻ 90°" in win.hover_label.text()

    for expected in (180, 270, 0):
        win._rotate_selected()
        assert win.model.cell_at(0, 0).rotation_deg == expected
        for neg in (False, True):
            for mir in (False, True):
                win.negative_cb.setChecked(neg)
                win.mirror_cb.setChecked(mir)
                win.canvas.repaint()


def test_profile_layer_ui_controls_and_auto_rect_preview(
    qtbot: QtBot, tmp_path: Path
) -> None:
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1280, 780)
    win.show()
    qtbot.waitExposed(win)

    base_min_w = win.minimumSizeHint().width()
    if QApplication.platformName() != "offscreen":
        assert base_min_w <= 1280
    assert win.profile_cb.isChecked() is False

    # Загружаем HLDI без CAD-контура и включаем экспорт контура -> авто-прямоугольник
    hldi = sorted(p for p in MULTI.glob("HLDI*") if p.is_file())
    assert win.load_files_into_selected(hldi) is True
    assert win.profile_cb.isChecked() is False
    win.profile_cb.setChecked(True)
    assert "●" in win.layer_radios[LayerId.PROFILE].text()
    assert win.minimumSizeHint().width() <= base_min_w + 10

    # На вкладке «Контур» Негатив и Зеркально заблокированы
    win.layer_radios[LayerId.PROFILE].setChecked(True)
    assert win.negative_cb.isEnabled() is False
    assert win.mirror_cb.isEnabled() is False
    win.canvas.repaint()

    # Возврат на медь снова включает чекбоксы
    win.layer_radios[LayerId.COPPER_TOP].setChecked(True)
    assert win.negative_cb.isEnabled() is True
    assert win.mirror_cb.isEnabled() is True

    # Экспорт создаёт _profile.gbr
    assert win.export_panel_to_file(tmp_path / "ui_prof") is True
    assert (tmp_path / "ui_prof_profile.gbr").exists()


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
        return str(target_path), "Комплект Gerber (*.gbr)"

    monkeypatch.setattr(QMessageBox, "warning", fake_warning)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", fake_save)

    fake_warning_reply = QMessageBox.StandardButton.No
    target_path = tmp_path / "cancel"
    win._on_export_panel()
    assert len(warnings_seen) == 1
    assert "Файл сверловки создан не будет" in warnings_seen[-1]
    assert save_calls == []

    fake_warning_reply = QMessageBox.StandardButton.Yes
    target_path = tmp_path / "only_gbr"
    win._on_export_panel()
    assert len(save_calls) == 1
    assert (tmp_path / "only_gbr_copper_top.gbr").exists()
    assert not (tmp_path / "only_gbr.drl").exists()

    win.fiducials_cb.setChecked(True)
    target_path = tmp_path / "fids_only"
    win._on_export_panel()
    assert "только автореперы" in warnings_seen[-1]
    assert (tmp_path / "fids_only.drl").exists()

    board_drl = MULTI / "Motor_driver.TXT"
    win.model.set_selected(0, 0, True)
    assert win.load_files_into_selected([board_drl]) is True
    target_path = tmp_path / "with_drill"
    win._on_export_panel()
    assert len(warnings_seen) == 3
    assert (tmp_path / "with_drill.drl").exists()


def test_lmb_drag_pans_without_toggling_selection(qtbot: QtBot) -> None:
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1160, 780)
    win.show()
    qtbot.waitExposed(win)

    canvas = win.canvas
    rect = canvas.cell_screen_rect(0, 0)
    assert rect is not None
    start = rect.center()
    end = QPointF(start.x() + 60.0, start.y() + 40.0)
    pan_before = QPointF(canvas._pan)

    canvas.mousePressEvent(
        QMouseEvent(
            QEvent.Type.MouseButtonPress, start, start, Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        )
    )
    canvas.mouseMoveEvent(
        QMouseEvent(
            QEvent.Type.MouseMove, end, end, Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        )
    )
    canvas.mouseReleaseEvent(
        QMouseEvent(
            QEvent.Type.MouseButtonRelease, end, end, Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
        )
    )
    assert canvas._user_adjusted_view is True
    assert abs((canvas._pan.x() - pan_before.x()) - 60.0) <= 1.0
    assert abs((canvas._pan.y() - pan_before.y()) - 40.0) <= 1.0
    assert win.model.selected == {(0, 0)}


def test_resize_keeps_grid_centered(qtbot: QtBot) -> None:
    win = MainWindow()
    qtbot.addWidget(win)
    base_w = max(960, win.minimumSizeHint().width())
    win.resize(base_w, 600)
    win.show()
    qtbot.waitExposed(win)

    for w, h in ((base_w + 400, 900), (base_w, 600)):
        win.resize(w, h)
        qtbot.wait(20)
        rect = win.canvas.panel_screen_rect()
        assert abs(rect.center().x() - win.canvas.width() / 2.0) <= 2.0
        assert abs(rect.center().y() - win.canvas.height() / 2.0) <= 2.0

    canvas = win.canvas
    center_pt = QPointF(canvas.width() / 2.0, canvas.height() / 2.0)
    canvas.wheelEvent(
        QWheelEvent(
            center_pt, center_pt, QPoint(0, 0), QPoint(0, 120),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase, False,
        )
    )
    old_w, old_h = canvas.width(), canvas.height()
    win.resize(base_w + 550, 950)
    qtbot.wait(20)
    assert canvas.width() != old_w and canvas.height() != old_h
    rect_z = canvas.panel_screen_rect()
    assert abs(rect_z.center().x() - canvas.width() / 2.0) <= 2.0
    assert abs(rect_z.center().y() - canvas.height() / 2.0) <= 2.0


def test_split_and_merge_subcells_in_ui(qtbot: QtBot) -> None:
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1160, 780)
    win.show()
    qtbot.waitExposed(win)

    win.rows_spin.setValue(2)
    win.cols_spin.setValue(2)
    win.model.clear_selection()
    top_id, bot_id = win.model.split_cell((0, 1), "horizontal")
    win.canvas.layout_changed.emit()
    assert "Занято: 0 / 5" in win.counts_label.text()

    r_top = win.canvas.cell_screen_rect(0, 1, (0,))
    assert r_top is not None
    qtbot.mouseClick(
        win.canvas, Qt.MouseButton.LeftButton,
        pos=QPoint(int(r_top.center().x()), int(r_top.center().y())),
    )
    assert top_id in win.model.selected
    assert win.load_gerber_into_selected(SAMPLE_SMALL) is True
    assert win.model.selected == set()

    win.fiducials_cb.setChecked(True)
    base = win.model.compute_export_layout()
    assert base.panel_width_mm >= 2.0 * FIDUCIAL_MARGIN_MM

    win.model.merge_cell(bot_id)
    win.canvas.layout_changed.emit()
    assert "Занято: 0 / 4" in win.counts_label.text()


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
    assert not renderer.render(src, mirror_x=False, negative=False, max_px=128).isNull()
    assert not renderer.render(src, mirror_x=True, negative=True, max_px=128).isNull()


def test_render_hatched_copper_has_no_antialiasing_seams() -> None:
    # Имитация заливки DipTrace: 40 линий 0.635 мм с шагом 0.6317 мм (перекрытие 3.3 мкм).
    aperture = ap.CircleAperture(diameter=0.635, unit=MM)
    lines = [
        go.Line(
            x1=1.0,
            y1=1.0 + i * 0.6317,
            x2=49.0,
            y2=1.0 + i * 0.6317,
            aperture=aperture,
            polarity_dark=True,
            unit=MM,
        )
        for i in range(40)
    ]
    src = GerberSource(
        path=Path("mem_diptrace_hatch.gbr"),
        name="mem_diptrace_hatch.gbr",
        gerber=GerberFile(objects=lines, import_settings=None),
        width_mm=50.0,
        height_mm=27.0,
    )
    img = CellRenderer().render(src, max_px=512)
    x0, x1 = int(img.width() * 0.2), int(img.width() * 0.8)
    y0, y1 = int(img.height() * 0.2), int(img.height() * 0.8)
    for y in range(y0, y1):
        for x in range(x0, x1):
            c = img.pixelColor(x, y)
            assert abs(c.red() - COPPER_COLOR.red()) <= 2
            assert abs(c.green() - COPPER_COLOR.green()) <= 2
            assert abs(c.blue() - COPPER_COLOR.blue()) <= 2


def test_theme_applies_cleanly_without_font_drift(qtbot: QtBot) -> None:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    apply_theme(app)
    s1 = app.font().pointSize()
    apply_theme(app)
    assert app.font().pointSize() == s1
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1160, 780)
    win.show()
    qtbot.waitExposed(win)
    assert not win.grab().isNull()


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
