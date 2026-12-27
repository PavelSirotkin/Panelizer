"""Главное окно приложения Panelizer."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from panelizer.gerber_io import DrillSource, GerberLoadError
from panelizer.layers import (
    ALL_LAYERS,
    LAYER_META,
    ImportTarget,
    LayerId,
    detect_import_target,
)
from panelizer.model import CellId, PanelModel, format_cell_label, parse_cell_id
from version import LABEL

from .canvas import PanelCanvas
from .layer_dialog import LayerImportDialog

__all__ = ["MainWindow", "resource_path"]

_FILE_FILTER = (
    "Gerber и Excellon (*.gbr *.gtl *.gbl *.gts *.gbs *.gto *.gbo *.gm1 *.gko *.gml "
    "*.ger *.art *.pho *.drl *.xln *.exc *.txt);;"
    "Файлы Gerber (*.gbr *.gtl *.gbl *.gts *.gbs *.gto *.gbo *.gm1 *.gko *.gml "
    "*.ger *.art *.pho);;"
    "Файлы сверловки Excellon (*.drl *.xln *.exc *.txt);;"
    "Все файлы (*.*)"
)


def resource_path(name: str) -> Path:
    """Найти ресурс (например icon.ico) при запуске из исходников и из Nuitka."""
    candidates = [
        Path(__file__).resolve().parent.parent.parent / name,
        Path(sys.argv[0]).resolve().parent / name,
    ]
    frozen_dir = getattr(sys, "_MEIPASS", None)
    if frozen_dir is not None:
        candidates.insert(0, Path(frozen_dir) / name)
    for path in candidates:
        if path.exists():
            return path
    return candidates[0]


def _load_app_icon() -> QIcon:
    for name in ("icon.ico", "icon.png"):
        path = resource_path(name)
        if path.exists():
            icon = QIcon(str(path))
            if not icon.isNull():
                return icon
    return QIcon()


def _make_card(title: str, parent: QWidget) -> tuple[QFrame, QVBoxLayout]:
    card = QFrame(parent)
    card.setObjectName("card")
    card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
    layout = QVBoxLayout(card)
    layout.setContentsMargins(12, 10, 12, 10)
    layout.setSpacing(8)
    header = QLabel(title.upper(), card)
    header.setObjectName("cardTitle")
    layout.addWidget(header)
    return card, layout


def _field_label(text: str, parent: QWidget) -> QLabel:
    label = QLabel(text, parent)
    label.setObjectName("fieldLabel")
    return label


class MainWindow(QMainWindow):
    """Главное окно: полоса слоёв -> рабочее поле -> строка состояния -> карточки."""

    def __init__(self) -> None:
        super().__init__()
        self.model = PanelModel(rows=1, cols=1, gap_x_mm=2.0, gap_y_mm=2.0)
        self.model.set_selected(0, 0, True)
        self._last_dir: Path = Path.cwd()
        self._hover_id: CellId | None = None
        self.layer_radios: dict[LayerId, QRadioButton] = {}
        self._layer_group = QButtonGroup(self)

        self.setWindowTitle(f"Panelizer {LABEL}")
        icon = _load_app_icon()
        if not icon.isNull():
            self.setWindowIcon(icon)
        self.resize(1160, 780)

        central = QWidget(self)
        root = QVBoxLayout(central)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        # 0. Полоса переключения слоёв над рабочим полем.
        root.addWidget(self._build_layer_bar(central))

        # 1. Рабочее поле — прямоугольник.
        self.canvas = PanelCanvas(self.model, central)
        canvas_frame = QFrame(central)
        canvas_frame.setObjectName("canvasFrame")
        frame_layout = QVBoxLayout(canvas_frame)
        frame_layout.setContentsMargins(1, 1, 1, 1)
        frame_layout.addWidget(self.canvas)
        root.addWidget(canvas_frame, stretch=1)

        # 2. Строка состояния прямо под рабочим полем.
        status_frame = QFrame(central)
        status_frame.setObjectName("statusBar")
        status_layout = QHBoxLayout(status_frame)
        status_layout.setContentsMargins(14, 7, 14, 7)
        status_layout.setSpacing(14)

        self.size_label = QLabel(status_frame)
        self.size_label.setObjectName("sizeValue")
        divider = QFrame(status_frame)
        divider.setObjectName("vDivider")
        divider.setFrameShape(QFrame.Shape.VLine)
        self.counts_label = QLabel(status_frame)
        self.counts_label.setObjectName("mutedStatus")
        self.hover_label = QLabel(status_frame)
        self.hover_label.setObjectName("mutedStatus")
        self.hover_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.hover_label.setMinimumWidth(0)
        self.hover_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        status_layout.addWidget(self.size_label)
        status_layout.addWidget(divider)
        status_layout.addWidget(self.counts_label)
        status_layout.addWidget(self.hover_label, stretch=1)
        root.addWidget(status_frame)

        # 3. Нижняя область управления (карточки).
        controls = QHBoxLayout()
        controls.setSpacing(10)
        controls.addWidget(self._build_panel_group(central))
        controls.addWidget(self._build_cells_group(central))
        controls.addWidget(self._build_transform_group(central))
        controls.addWidget(self._build_export_group(central))
        root.addLayout(controls)

        self.setCentralWidget(central)

        self.canvas.selection_changed.connect(self._refresh_status)
        self.canvas.layout_changed.connect(self._on_layout_changed)
        self.canvas.cell_hovered.connect(self._on_cell_hovered)

        QShortcut(QKeySequence.StandardKey.SelectAll, self, self._select_all)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, self._clear_selection)
        QShortcut(QKeySequence.StandardKey.Delete, self, self._clear_selected)
        QShortcut(QKeySequence(Qt.Key.Key_R), self, self._rotate_selected)

        self._sync_layer_controls()
        self._refresh_status()

    def _build_layer_bar(self, parent: QWidget) -> QFrame:
        bar = QFrame(parent)
        bar.setObjectName("layerBar")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(12, 6, 12, 6)
        layout.setSpacing(6)

        title = QLabel("СЛОЙ", bar)
        title.setObjectName("cardTitle")
        layout.addWidget(title)
        layout.addSpacing(6)

        for idx, layer_id in enumerate(ALL_LAYERS):
            meta = LAYER_META[layer_id]
            radio = QRadioButton(meta.label, bar)
            radio.setToolTip(f"Переключить видимый слой на «{meta.label}»")
            self._layer_group.addButton(radio, idx)
            self.layer_radios[layer_id] = radio
            layout.addWidget(radio)
            if layer_id == self.model.active_layer:
                radio.setChecked(True)
            radio.toggled.connect(
                lambda checked, lid=layer_id: self._on_layer_selected(lid, checked)
            )

        layout.addStretch(1)
        return bar

    def _build_panel_group(self, parent: QWidget) -> QFrame:
        card, card_layout = _make_card("Панель", parent)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)

        self.rows_spin = QSpinBox(card)
        self.rows_spin.setRange(1, 50)
        self.rows_spin.setValue(self.model.rows)

        self.cols_spin = QSpinBox(card)
        self.cols_spin.setRange(1, 50)
        self.cols_spin.setValue(self.model.cols)

        self.gap_x_spin = QDoubleSpinBox(card)
        self.gap_x_spin.setRange(0.0, 200.0)
        self.gap_x_spin.setDecimals(2)
        self.gap_x_spin.setSingleStep(0.5)
        self.gap_x_spin.setValue(self.model.gap_x_mm)
        self.gap_x_spin.setSuffix(" мм")

        self.gap_y_spin = QDoubleSpinBox(card)
        self.gap_y_spin.setRange(0.0, 200.0)
        self.gap_y_spin.setDecimals(2)
        self.gap_y_spin.setSingleStep(0.5)
        self.gap_y_spin.setValue(self.model.gap_y_mm)
        self.gap_y_spin.setSuffix(" мм")

        grid.addWidget(_field_label("Строки", card), 0, 0)
        grid.addWidget(self.rows_spin, 0, 1)
        grid.addWidget(_field_label("Столбцы", card), 1, 0)
        grid.addWidget(self.cols_spin, 1, 1)
        grid.addWidget(_field_label("Зазор X", card), 0, 2)
        grid.addWidget(self.gap_x_spin, 0, 3)
        grid.addWidget(_field_label("Зазор Y", card), 1, 2)
        grid.addWidget(self.gap_y_spin, 1, 3)
        card_layout.addLayout(grid)

        self.rows_spin.valueChanged.connect(self._on_grid_changed)
        self.cols_spin.valueChanged.connect(self._on_grid_changed)
        self.gap_x_spin.valueChanged.connect(self._on_gaps_changed)
        self.gap_y_spin.valueChanged.connect(self._on_gaps_changed)
        return card

    def _build_cells_group(self, parent: QWidget) -> QFrame:
        card, card_layout = _make_card("Ячейки", parent)
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)

        self.load_btn = QPushButton("Файл…", card)
        self.load_btn.setObjectName("secondaryAccent")
        self.load_btn.setToolTip(
            "Загрузить комплект Gerber и/или Excellon в выбранные ячейки"
        )
        self.clear_btn = QPushButton("Очистить", card)
        self.clear_btn.setObjectName("dangerButton")
        self.select_all_btn = QPushButton("Выбрать все", card)
        self.deselect_btn = QPushButton("Снять выбор", card)
        self.rotate_btn = QPushButton("Повернуть 90°", card)
        self.rotate_btn.setToolTip("Повернуть выбранные ячейки на 90° по часовой (R)")
        self.fit_btn = QPushButton("Вписать", card)
        self.fit_btn.setToolTip("Вписать всю сетку в рабочее поле")

        grid.addWidget(self.load_btn, 0, 0)
        grid.addWidget(self.clear_btn, 0, 1)
        grid.addWidget(self.rotate_btn, 0, 2)
        grid.addWidget(self.select_all_btn, 1, 0)
        grid.addWidget(self.deselect_btn, 1, 1)
        grid.addWidget(self.fit_btn, 1, 2)
        card_layout.addLayout(grid)

        self.load_btn.clicked.connect(self._on_load_file)
        self.clear_btn.clicked.connect(self._clear_selected)
        self.rotate_btn.clicked.connect(self._rotate_selected)
        self.select_all_btn.clicked.connect(self._select_all)
        self.deselect_btn.clicked.connect(self._clear_selection)
        self.fit_btn.clicked.connect(self.canvas.fit_view)
        return card

    def _build_transform_group(self, parent: QWidget) -> QFrame:
        card, card_layout = _make_card("Активный слой", parent)
        self.negative_cb = QCheckBox("Негатив", card)
        self.negative_cb.setToolTip(
            "Инвертировать полярность активного слоя (по умолчанию выключено — "
            "ALIS сам ставит негатив для маски)"
        )
        self.mirror_cb = QCheckBox("Зеркально", card)
        self.mirror_cb.setToolTip(
            "Отзеркалить всю панель по горизонтали для активного слоя "
            "(по умолчанию выключено — ALIS сам зеркалит нижние слои вместе со сверловкой)"
        )
        card_layout.addWidget(self.negative_cb)
        card_layout.addWidget(self.mirror_cb)
        card_layout.addStretch(1)

        self.negative_cb.toggled.connect(self._on_layer_flags_changed)
        self.mirror_cb.toggled.connect(self._on_layer_flags_changed)
        return card

    def _build_export_group(self, parent: QWidget) -> QFrame:
        card, card_layout = _make_card("Экспорт", parent)
        self.export_btn = QPushButton("Создать панель", card)
        self.export_btn.setObjectName("primaryButton")
        self.export_btn.setMinimumWidth(190)
        self.export_btn.clicked.connect(self._on_export_panel)

        opts_grid = QGridLayout()
        opts_grid.setContentsMargins(0, 0, 0, 0)
        opts_grid.setHorizontalSpacing(12)
        opts_grid.setVerticalSpacing(4)

        self.fiducials_cb = QCheckBox("Автореперы (Ø 0.5 мм)", card)
        self.fiducials_cb.setToolTip(
            "Добавить 4 опорные апертуры Ø 0.5 мм по углам панели во все слои Gerber; "
            "при включённой «Сверловке» координаты реперов также пишутся в .drl"
        )
        self.fiducials_cb.toggled.connect(self._on_fiducials_changed)

        self.drill_cb = QCheckBox("Сверловка", card)
        self.drill_cb.setToolTip(
            "Сохранить единый верхний Excellon-файл отверстий (<имя>.drl, "
            "с автореперами при включении) и отдельный файл слотов (<имя>_slots.drl) "
            "при наличии пазов"
        )
        self.drill_cb.toggled.connect(self.model.set_export_drill)

        self.profile_cb = QCheckBox("Контур", card)
        self.profile_cb.setToolTip(
            "Сохранить Gerber обрезки (<имя>_profile.gbr) для ExcellonToG-Code: "
            "CAD-контуры плат с внутренними вырезами, а для ячеек без контура — "
            "прямоугольник по габариту"
        )
        self.profile_cb.toggled.connect(self._on_profile_export_changed)

        self.normalize_hatch_cb = QCheckBox("Оптимизировать заливки", card)
        self.normalize_hatch_cb.setChecked(self.model.normalize_hatch)
        self.normalize_hatch_cb.setToolTip(
            "Сводить штрихованные заливки (DipTrace и аналоги) в компактные полигоны "
            "G36/G37 при экспорте (кроме слоя «Контур»)"
        )
        self.normalize_hatch_cb.toggled.connect(self.model.set_normalize_hatch)

        opts_grid.addWidget(self.fiducials_cb, 0, 0)
        opts_grid.addWidget(self.drill_cb, 0, 1)
        opts_grid.addWidget(self.profile_cb, 1, 0)
        opts_grid.addWidget(self.normalize_hatch_cb, 1, 1)

        card_layout.addWidget(self.export_btn)
        card_layout.addLayout(opts_grid)
        return card

    def _on_layer_selected(self, layer_id: LayerId, checked: bool) -> None:
        if not checked:
            return
        self.model.set_active_layer(layer_id)
        self._sync_layer_controls()
        self.canvas.update()
        self._refresh_status()

    def _on_layer_flags_changed(self) -> None:
        self.model.set_layer_settings(
            self.model.active_layer,
            negative=self.negative_cb.isChecked(),
            mirror_x=self.mirror_cb.isChecked(),
        )
        self.canvas.update()
        self._refresh_status()

    def _sync_layer_controls(self) -> None:
        is_profile = self.model.active_layer == LayerId.PROFILE
        st = self.model.settings_for()
        self.negative_cb.blockSignals(True)
        self.mirror_cb.blockSignals(True)
        self.negative_cb.setChecked(False if is_profile else st.negative)
        self.mirror_cb.setChecked(False if is_profile else st.mirror_x)
        self.negative_cb.setEnabled(not is_profile)
        self.mirror_cb.setEnabled(not is_profile)
        self.negative_cb.blockSignals(False)
        self.mirror_cb.blockSignals(False)

        radio = self.layer_radios.get(self.model.active_layer)
        if radio is not None and not radio.isChecked():
            radio.blockSignals(True)
            radio.setChecked(True)
            radio.blockSignals(False)

    def _refresh_layer_indicators(self) -> None:
        populated = self.model.populated_layers()
        auto_profile_active = self.model.export_profile and self.model.occupied_count > 0
        for layer_id, radio in self.layer_radios.items():
            meta = LAYER_META[layer_id]
            filled = layer_id in populated or (
                layer_id == LayerId.PROFILE and auto_profile_active
            )
            marker = "● " if filled else "○ "
            radio.setText(f"{marker}{meta.label}")

    def _on_grid_changed(self) -> None:
        self.model.set_grid(self.rows_spin.value(), self.cols_spin.value())
        self.canvas.fit_view()
        self._refresh_status()

    def _on_gaps_changed(self) -> None:
        self.model.set_gaps(self.gap_x_spin.value(), self.gap_y_spin.value())
        self.canvas.fit_view()
        self._refresh_status()

    def _on_fiducials_changed(self, checked: bool) -> None:
        self.model.set_auto_fiducials(checked)
        self.canvas.fit_view()
        self._refresh_status()

    def _on_profile_export_changed(self, checked: bool) -> None:
        self.model.set_export_profile(checked)
        self.canvas.update()
        self._refresh_status()

    def _on_layout_changed(self) -> None:
        self.canvas.fit_view()
        self._refresh_status()

    def _select_all(self) -> None:
        self.model.select_all()
        self.canvas.update()
        self._refresh_status()

    def _clear_selection(self) -> None:
        self.model.clear_selection()
        self.canvas.update()
        self._refresh_status()

    def _clear_selected(self) -> None:
        if not self.model.selected:
            return
        self.model.clear_selected()
        self.canvas.fit_view()
        self._refresh_status()

    def _rotate_selected(self) -> None:
        if self.model.rotate_selected(90) > 0:
            self.canvas.fit_view()
            self._refresh_status()

    def _on_load_file(self) -> None:
        if not self.model.selected:
            QMessageBox.information(
                self,
                "Загрузка файла",
                "Сначала выберите одну или несколько ячеек на сетке.",
            )
            return

        file_list, _ = QFileDialog.getOpenFileNames(
            self,
            "Выберите файлы Gerber и/или Excellon",
            str(self._last_dir),
            _FILE_FILTER,
        )
        if not file_list:
            return

        paths = [Path(item) for item in file_list]
        self._last_dir = paths[0].parent

        try:
            detected = [detect_import_target(p) for p in paths]
        except GerberLoadError as exc:
            QMessageBox.critical(self, "Ошибка чтения файла", str(exc))
            return

        if len(detected) >= 2 or not detected[0].confident:
            dlg = LayerImportDialog(
                detected,
                fallback_layer=self.model.active_layer,
                parent=self,
            )
            if dlg.exec() != LayerImportDialog.DialogCode.Accepted:
                return
            assignments = dlg.assignments()
        else:
            assignments = [(item.path, item.target) for item in detected]

        self.assign_files_into_selected(assignments)

    def assign_files_into_selected(
        self,
        assignments: Sequence[tuple[Path, ImportTarget]],
    ) -> bool:
        """Загрузить файлы по явно заданным слоям в выбранные ячейки."""
        active_items = [(p, t) for p, t in assignments if t != "skip"]
        if not active_items:
            return False
        try:
            loaded = self.model.assign_files_to_selected(active_items)
        except (GerberLoadError, ValueError) as exc:
            QMessageBox.critical(self, "Ошибка загрузки файла", str(exc))
            return False

        if any(isinstance(item, DrillSource) for item in loaded):
            self.drill_cb.setChecked(True)
        if any(target == LayerId.PROFILE for _, target in active_items):
            self.profile_cb.setChecked(True)

        # Если активный слой пуст, переключаемся на первый загруженный Gerber-слой.
        populated = self.model.populated_layers()
        if self.model.active_layer not in populated and populated:
            for _, target in active_items:
                if isinstance(target, LayerId):
                    self.model.set_active_layer(target)
                    break

        self.model.clear_selection()
        self._sync_layer_controls()
        self.canvas.fit_view()
        self._refresh_status()

        warn_count = sum(len(item.warnings) for item in loaded)
        if warn_count:
            tooltip = "\n".join(item.name for item in loaded)
            self._set_hover_text(
                f"Загружено файлов: {len(loaded)} ({warn_count} предупрежд.)",
                tooltip,
            )
        return True

    def load_files_into_selected(self, paths: Sequence[Path]) -> bool:
        """Автоопределить слои и загрузить файлы в выбранные ячейки."""
        if not paths:
            return False
        try:
            detected = [detect_import_target(p) for p in paths]
        except GerberLoadError as exc:
            QMessageBox.critical(self, "Ошибка загрузки файла", str(exc))
            return False
        assignments: list[tuple[Path, ImportTarget]] = []
        for item in detected:
            target = item.target
            if target == "skip" and item.source == "":
                target = self.model.active_layer
            assignments.append((item.path, target))
        return self.assign_files_into_selected(assignments)

    def load_gerber_into_selected(self, path: Path) -> bool:
        """Загрузить один файл (Gerber или Excellon) в выбранные ячейки."""
        return self.load_files_into_selected([path])

    def _confirm_export_drill(self) -> bool:
        if not self.model.export_drill or self.model.has_drill:
            return True
        if self.model.auto_fiducials:
            message = (
                "Включена опция «Сверловка», но исходные файлы сверловки (Excellon) "
                "не загружены.\nВ файл сверловки (.drl) попадут только автореперы.\n\n"
                "Продолжить сохранение?"
            )
        else:
            message = (
                "Включена опция «Сверловка», но исходные файлы сверловки (Excellon) "
                "не загружены.\nФайл сверловки создан не будет.\n\n"
                "Сохранить только Gerber?"
            )
        reply = QMessageBox.warning(
            self,
            "Сверловка не загружена",
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def _on_export_panel(self) -> None:
        if self.model.occupied_count == 0:
            QMessageBox.information(self, "Создать панель", "Панель пуста: загрузите файлы.")
            return
        if not self._confirm_export_drill():
            return

        file_str, _ = QFileDialog.getSaveFileName(
            self,
            "Базовое имя комплекта панели",
            str(self._last_dir / "panel"),
            "Комплект Gerber (*.gbr);;Все файлы (*.*)",
        )
        if not file_str:
            return

        base_path = Path(file_str)
        self._last_dir = base_path.parent
        self.export_panel_to_file(base_path)

    def export_panel_to_file(self, base_path: Path) -> bool:
        """Сохранить весь загруженный комплект слоёв (и один .drl при включении)."""
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        cursor_active = True
        try:
            written = self.model.export_bundle(base_path)
        except (GerberLoadError, ValueError, OSError) as exc:
            QApplication.restoreOverrideCursor()
            cursor_active = False
            QMessageBox.critical(self, "Ошибка сохранения панели", str(exc))
            return False
        finally:
            if cursor_active:
                QApplication.restoreOverrideCursor()

        layout = self.model.compute_export_layout()
        size_part = f"{layout.panel_width_mm:.2f} × {layout.panel_height_mm:.2f} мм"
        tooltip = "\n".join(p.name for p in written)
        if len(written) <= 2:
            names = ", ".join(p.name for p in written)
            text = f"Сохранено ({len(written)}): {names} ({size_part})"
        else:
            text = f"Сохранено файлов: {len(written)} ({size_part})"
        self._set_hover_text(text, tooltip)
        return True

    def _set_hover_text(self, text: str, tooltip: str = "") -> None:
        self.hover_label.setText(text)
        self.hover_label.setToolTip(tooltip or text)

    def _on_cell_hovered(self, cell_id: CellId | None) -> None:
        self._hover_id = cell_id
        self._update_hover_label()

    def _update_hover_label(self) -> None:
        if self._hover_id is None:
            self._set_hover_text("")
            return
        row, col, _ = parse_cell_id(self._hover_id)
        if not (0 <= row < self.model.rows and 0 <= col < self.model.cols):
            self._set_hover_text("")
            return
        label = format_cell_label(self._hover_id)
        cell = self.model.cell_at_id(self._hover_id)
        if cell.is_empty:
            self._set_hover_text(f"Ячейка [{label}]: пусто")
            return
        parts: list[str] = [
            LAYER_META[lid].short_label
            for lid in ALL_LAYERS
            if lid in cell.layers
        ]
        if cell.drill is not None:
            drill_info = f"СВ {len(cell.drill.holes)} отв."
            if cell.drill.slots:
                drill_info += f", {len(cell.drill.slots)} паз."
            parts.append(drill_info)
        if cell.rotation_deg != 0:
            parts.append(f"↻ {cell.rotation_deg}°")
        self._set_hover_text(
            f"Ячейка [{label}]: {' · '.join(parts)} "
            f"({cell.effective_width_mm:.2f} × {cell.effective_height_mm:.2f} мм)"
        )

    def _refresh_status(self) -> None:
        self._refresh_layer_indicators()
        layout = self.model.compute_export_layout()
        if layout.placements:
            self.size_label.setText(
                f"Размер панели: {layout.panel_width_mm:.2f} × {layout.panel_height_mm:.2f} мм"
            )
        else:
            self.size_label.setText("Размер панели: —")

        self.counts_label.setText(
            f"Выбрано: {len(self.model.selected)}  ·  "
            f"Занято: {self.model.occupied_count} / {self.model.total_cells}"
        )
        self.export_btn.setEnabled(self.model.occupied_count > 0)
        self._update_hover_label()
