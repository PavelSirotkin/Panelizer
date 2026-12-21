"""Главное окно приложения Panelizer."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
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
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from panelizer.gerber_io import DrillSource, GerberLoadError
from panelizer.model import CellId, PanelModel, format_cell_label, parse_cell_id
from version import VERSION

from .canvas import PanelCanvas

__all__ = ["MainWindow", "resource_path"]

_FILE_FILTER = (
    "Gerber и Excellon (*.gbr *.gtl *.gbl *.gts *.gbs *.gto *.gbo *.gm1 *.ger *.art *.pho "
    "*.drl *.xln *.exc *.txt);;"
    "Файлы Gerber (*.gbr *.gtl *.gbl *.gts *.gbs *.gto *.gbo *.gm1 *.ger *.art *.pho);;"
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
    """Главное окно: рабочее поле -> строка состояния -> нижние карточки управления."""

    def __init__(self) -> None:
        super().__init__()
        self.model = PanelModel(rows=2, cols=2, gap_x_mm=2.0, gap_y_mm=2.0)
        self._last_dir: Path = Path.cwd()
        self._hover_id: CellId | None = None

        self.setWindowTitle(f"Panelizer {VERSION}")
        icon = _load_app_icon()
        if not icon.isNull():
            self.setWindowIcon(icon)
        self.resize(1120, 760)

        central = QWidget(self)
        root = QVBoxLayout(central)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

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

        self._refresh_status()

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
            "Загрузить Gerber и/или Excellon в выбранные ячейки "
            "(можно выбрать оба файла сразу)"
        )
        self.clear_btn = QPushButton("Очистить", card)
        self.clear_btn.setObjectName("dangerButton")
        self.select_all_btn = QPushButton("Выбрать все", card)
        self.deselect_btn = QPushButton("Снять выбор", card)
        self.fit_btn = QPushButton("Вписать", card)
        self.fit_btn.setToolTip("Вписать всю сетку в рабочее поле")

        grid.addWidget(self.load_btn, 0, 0)
        grid.addWidget(self.clear_btn, 0, 1)
        grid.addWidget(self.select_all_btn, 1, 0)
        grid.addWidget(self.deselect_btn, 1, 1)
        grid.addWidget(self.fit_btn, 0, 2, 2, 1)
        card_layout.addLayout(grid)

        self.load_btn.clicked.connect(self._on_load_file)
        self.clear_btn.clicked.connect(self._clear_selected)
        self.select_all_btn.clicked.connect(self._select_all)
        self.deselect_btn.clicked.connect(self._clear_selection)
        self.fit_btn.clicked.connect(self.canvas.fit_view)
        return card

    def _build_transform_group(self, parent: QWidget) -> QFrame:
        card, card_layout = _make_card("Преобразования", parent)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)

        self.negative_cb = QCheckBox("Негатив", card)
        self.mirror_cb = QCheckBox("Зеркально", card)

        self.neg_margin_spin = QDoubleSpinBox(card)
        self.neg_margin_spin.setRange(0.0, 50.0)
        self.neg_margin_spin.setDecimals(2)
        self.neg_margin_spin.setSingleStep(0.5)
        self.neg_margin_spin.setValue(0.0)
        self.neg_margin_spin.setSuffix(" мм")
        self.neg_margin_spin.setEnabled(False)
        self.neg_margin_spin.setToolTip(
            "Дополнительная рамка тёмного фона вокруг негативной платы (в мм)"
        )

        self.apply_btn = QPushButton("Применить к выбранным", card)

        grid.addWidget(self.negative_cb, 0, 0)
        grid.addWidget(_field_label("Поле", card), 0, 1)
        grid.addWidget(self.neg_margin_spin, 0, 2)
        grid.addWidget(self.mirror_cb, 1, 0)
        grid.addWidget(self.apply_btn, 1, 1, 1, 2)
        card_layout.addLayout(grid)

        self.negative_cb.toggled.connect(self.neg_margin_spin.setEnabled)
        self.apply_btn.clicked.connect(self._on_apply_transforms)
        return card

    def _build_export_group(self, parent: QWidget) -> QFrame:
        card, card_layout = _make_card("Экспорт", parent)
        self.export_btn = QPushButton("Создать панель", card)
        self.export_btn.setObjectName("primaryButton")
        self.export_btn.setMinimumWidth(180)
        self.export_btn.clicked.connect(self._on_export_panel)

        opts_row = QHBoxLayout()
        opts_row.setContentsMargins(0, 0, 0, 0)
        opts_row.setSpacing(12)

        self.fiducials_cb = QCheckBox("Автореперы (Ø 0.5 мм)", card)
        self.fiducials_cb.setToolTip(
            "Добавить 4 опорные апертуры Ø 0.5 мм по углам панели в Gerber; "
            "при включённой «Сверловке» координаты реперов также пишутся в .drl"
        )
        self.fiducials_cb.toggled.connect(self._on_fiducials_changed)

        self.drill_cb = QCheckBox("Сверловка", card)
        self.drill_cb.setToolTip(
            "При сохранении панели создать Excellon-файл (.drl) "
            "со сверловкой всех ячеек (и автореперами, если они включены)"
        )
        self.drill_cb.toggled.connect(self.model.set_export_drill)

        opts_row.addWidget(self.fiducials_cb)
        opts_row.addWidget(self.drill_cb)

        card_layout.addWidget(self.export_btn)
        card_layout.addLayout(opts_row)
        return card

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
            "Выберите Gerber и/или Excellon",
            str(self._last_dir),
            _FILE_FILTER,
        )
        if not file_list:
            return

        paths = [Path(item) for item in file_list]
        self._last_dir = paths[0].parent
        self.load_files_into_selected(paths)

    def load_files_into_selected(self, paths: Sequence[Path]) -> bool:
        """Загрузить Gerber и/или Excellon файлы в выбранные ячейки и обновить UI."""
        if not paths:
            return False
        try:
            loaded = self.model.load_files_to_selected(paths)
        except (GerberLoadError, ValueError) as exc:
            QMessageBox.critical(self, "Ошибка загрузки файла", str(exc))
            return False

        if any(isinstance(item, DrillSource) for item in loaded):
            self.drill_cb.setChecked(True)

        self.model.clear_selection()
        self.canvas.fit_view()
        self._refresh_status()

        warn_count = sum(len(item.warnings) for item in loaded)
        if warn_count:
            names = ", ".join(item.name for item in loaded)
            self.hover_label.setText(f"Загружено: {names} ({warn_count} предупрежд.)")
        return True

    def load_gerber_into_selected(self, path: Path) -> bool:
        """Загрузить один файл (Gerber или Excellon) в выбранные ячейки."""
        return self.load_files_into_selected([path])

    def _on_apply_transforms(self) -> None:
        if not self.model.selected:
            QMessageBox.information(
                self,
                "Преобразования",
                "Сначала выберите ячейки, к которым нужно применить параметры.",
            )
            return
        self.model.apply_transforms_to_selected(
            negative=self.negative_cb.isChecked(),
            negative_margin_mm=self.neg_margin_spin.value(),
            mirror_x=self.mirror_cb.isChecked(),
        )
        self.canvas.fit_view()
        self._refresh_status()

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
            QMessageBox.information(self, "Создать панель", "Панель пуста: загрузите Gerber.")
            return
        if not self._confirm_export_drill():
            return

        file_str, _ = QFileDialog.getSaveFileName(
            self,
            "Сохранить панель Gerber",
            str(self._last_dir / "panel.gbr"),
            "Файлы Gerber (*.gbr);;Все файлы (*.*)",
        )
        if not file_str:
            return

        out_path = Path(file_str)
        if not out_path.suffix:
            out_path = out_path.with_suffix(".gbr")
        self._last_dir = out_path.parent
        self.export_panel_to_file(out_path)

    def export_panel_to_file(self, out_path: Path) -> bool:
        """Сохранить текущую панель в файл и сообщить результат."""
        try:
            self.model.export_gerber(out_path)
        except (GerberLoadError, ValueError, OSError) as exc:
            QMessageBox.critical(self, "Ошибка сохранения панели", str(exc))
            return False

        layout = self.model.compute_export_layout()
        drl_path = out_path.with_suffix(".drl")
        holes, slots = self.model.collect_panel_drill(layout)
        size_part = f"{layout.panel_width_mm:.2f} × {layout.panel_height_mm:.2f} мм"
        if holes or slots:
            self.hover_label.setText(
                f"Сохранено: {out_path.name} + {drl_path.name} ({size_part})"
            )
        elif self.model.export_drill:
            self.hover_label.setText(
                f"Сохранено: {out_path.name} (сверловка не загружена — .drl не создан)"
            )
        else:
            self.hover_label.setText(f"Сохранено: {out_path.name} ({size_part})")
        return True

    def _on_cell_hovered(self, cell_id: CellId | None) -> None:
        self._hover_id = cell_id
        self._update_hover_label()

    def _update_hover_label(self) -> None:
        if self._hover_id is None:
            self.hover_label.setText("")
            return
        row, col, _ = parse_cell_id(self._hover_id)
        if not (0 <= row < self.model.rows and 0 <= col < self.model.cols):
            self.hover_label.setText("")
            return
        label = format_cell_label(self._hover_id)
        cell = self.model.cell_at_id(self._hover_id)
        if cell.is_empty:
            self.hover_label.setText(f"Ячейка [{label}]: пусто")
            return
        names: list[str] = []
        if cell.source is not None:
            names.append(cell.source.name)
        if cell.drill is not None:
            drill_info = f"{cell.drill.name} ({len(cell.drill.holes)} отв."
            if cell.drill.slots:
                drill_info += f", {len(cell.drill.slots)} паз."
            drill_info += ")"
            names.append(drill_info)
        tags: list[str] = []
        if cell.negative:
            if cell.negative_margin_mm > 0.0:
                tags.append(f"Негатив (+{cell.negative_margin_mm:g} мм)")
            else:
                tags.append("Негатив")
        if cell.mirror_x:
            tags.append("Зеркало")
        tag_str = f"  [{' | '.join(tags)}]" if tags else ""
        self.hover_label.setText(
            f"Ячейка [{label}]: {' + '.join(names)} "
            f"({cell.effective_width_mm:.2f} × {cell.effective_height_mm:.2f} мм){tag_str}"
        )

    def _refresh_status(self) -> None:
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
