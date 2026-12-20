"""Главное окно приложения Panelizer."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from panelizer.gerber_io import GerberLoadError
from panelizer.model import PanelModel
from version import VERSION

from .canvas import PanelCanvas

__all__ = ["MainWindow", "resource_path"]

_GERBER_FILTER = (
    "Файлы Gerber (*.gbr *.gtl *.gbl *.gts *.gbs *.gto *.gbo *.gm1 *.ger *.art *.pho);;"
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


class MainWindow(QMainWindow):
    """Главное окно: рабочее поле -> строка состояния -> нижние кнопки управления."""

    def __init__(self) -> None:
        super().__init__()
        self.model = PanelModel(rows=2, cols=2, gap_x_mm=2.0, gap_y_mm=2.0)
        self._last_dir: Path = Path.cwd()
        self._hover_pos: tuple[int, int] | None = None

        self.setWindowTitle(f"Panelizer {VERSION}")
        icon = _load_app_icon()
        if not icon.isNull():
            self.setWindowIcon(icon)
        self.resize(980, 720)

        central = QWidget(self)
        root = QVBoxLayout(central)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        # 1. Рабочее поле — прямоугольник.
        self.canvas = PanelCanvas(self.model, central)
        canvas_frame = QFrame(central)
        canvas_frame.setFrameShape(QFrame.Shape.StyledPanel)
        canvas_frame.setLineWidth(1)
        frame_layout = QVBoxLayout(canvas_frame)
        frame_layout.setContentsMargins(0, 0, 0, 0)
        frame_layout.addWidget(self.canvas)
        root.addWidget(canvas_frame, stretch=1)

        # 2. Строка состояния прямо под рабочим полем.
        status_frame = QFrame(central)
        status_frame.setFrameShape(QFrame.Shape.StyledPanel)
        status_layout = QHBoxLayout(status_frame)
        status_layout.setContentsMargins(10, 5, 10, 5)
        status_layout.setSpacing(18)

        self.size_label = QLabel(status_frame)
        self.counts_label = QLabel(status_frame)
        self.hover_label = QLabel(status_frame)
        self.hover_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        status_layout.addWidget(self.size_label)
        status_layout.addWidget(self.counts_label)
        status_layout.addWidget(self.hover_label, stretch=1)
        root.addWidget(status_frame)

        # 3. Нижняя область управления.
        controls = QHBoxLayout()
        controls.setSpacing(8)
        controls.addWidget(self._build_panel_group(central))
        controls.addWidget(self._build_cells_group(central))
        controls.addWidget(self._build_transform_group(central))
        controls.addWidget(self._build_export_group(central))
        root.addLayout(controls)

        self.setCentralWidget(central)

        self.canvas.selection_changed.connect(self._refresh_status)
        self.canvas.cell_hovered.connect(self._on_cell_hovered)

        QShortcut(QKeySequence.StandardKey.SelectAll, self, self._select_all)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, self._clear_selection)
        QShortcut(QKeySequence.StandardKey.Delete, self, self._clear_selected)

        self._refresh_status()

    def _build_panel_group(self, parent: QWidget) -> QGroupBox:
        group = QGroupBox("Панель", parent)
        grid = QGridLayout(group)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)

        self.rows_spin = QSpinBox(group)
        self.rows_spin.setRange(1, 50)
        self.rows_spin.setValue(self.model.rows)

        self.cols_spin = QSpinBox(group)
        self.cols_spin.setRange(1, 50)
        self.cols_spin.setValue(self.model.cols)

        self.gap_x_spin = QDoubleSpinBox(group)
        self.gap_x_spin.setRange(0.0, 200.0)
        self.gap_x_spin.setDecimals(2)
        self.gap_x_spin.setSingleStep(0.5)
        self.gap_x_spin.setValue(self.model.gap_x_mm)
        self.gap_x_spin.setSuffix(" мм")

        self.gap_y_spin = QDoubleSpinBox(group)
        self.gap_y_spin.setRange(0.0, 200.0)
        self.gap_y_spin.setDecimals(2)
        self.gap_y_spin.setSingleStep(0.5)
        self.gap_y_spin.setValue(self.model.gap_y_mm)
        self.gap_y_spin.setSuffix(" мм")

        grid.addWidget(QLabel("Строки:", group), 0, 0)
        grid.addWidget(self.rows_spin, 0, 1)
        grid.addWidget(QLabel("Столбцы:", group), 1, 0)
        grid.addWidget(self.cols_spin, 1, 1)
        grid.addWidget(QLabel("Зазор X:", group), 0, 2)
        grid.addWidget(self.gap_x_spin, 0, 3)
        grid.addWidget(QLabel("Зазор Y:", group), 1, 2)
        grid.addWidget(self.gap_y_spin, 1, 3)

        self.rows_spin.valueChanged.connect(self._on_grid_changed)
        self.cols_spin.valueChanged.connect(self._on_grid_changed)
        self.gap_x_spin.valueChanged.connect(self._on_gaps_changed)
        self.gap_y_spin.valueChanged.connect(self._on_gaps_changed)
        return group

    def _build_cells_group(self, parent: QWidget) -> QGroupBox:
        group = QGroupBox("Ячейки", parent)
        grid = QGridLayout(group)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(4)

        self.load_btn = QPushButton("Файл…", group)
        self.clear_btn = QPushButton("Очистить", group)
        self.select_all_btn = QPushButton("Выбрать все", group)
        self.deselect_btn = QPushButton("Снять выбор", group)
        self.fit_btn = QPushButton("Вписать", group)

        grid.addWidget(self.load_btn, 0, 0)
        grid.addWidget(self.clear_btn, 0, 1)
        grid.addWidget(self.select_all_btn, 1, 0)
        grid.addWidget(self.deselect_btn, 1, 1)
        grid.addWidget(self.fit_btn, 0, 2, 2, 1)

        self.load_btn.clicked.connect(self._on_load_file)
        self.clear_btn.clicked.connect(self._clear_selected)
        self.select_all_btn.clicked.connect(self._select_all)
        self.deselect_btn.clicked.connect(self._clear_selection)
        self.fit_btn.clicked.connect(self.canvas.fit_view)
        return group

    def _build_transform_group(self, parent: QWidget) -> QGroupBox:
        group = QGroupBox("Преобразования", parent)
        grid = QGridLayout(group)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)

        self.negative_cb = QCheckBox("Негатив", group)
        self.mirror_cb = QCheckBox("Зеркально", group)

        self.neg_margin_spin = QDoubleSpinBox(group)
        self.neg_margin_spin.setRange(0.0, 50.0)
        self.neg_margin_spin.setDecimals(2)
        self.neg_margin_spin.setSingleStep(0.5)
        self.neg_margin_spin.setValue(0.0)
        self.neg_margin_spin.setSuffix(" мм")
        self.neg_margin_spin.setEnabled(False)
        self.neg_margin_spin.setToolTip(
            "Дополнительная рамка тёмного фона вокруг негативной платы (в мм)"
        )

        self.apply_btn = QPushButton("Применить к выбранным", group)

        grid.addWidget(self.negative_cb, 0, 0)
        grid.addWidget(QLabel("Отступ:", group), 0, 1)
        grid.addWidget(self.neg_margin_spin, 0, 2)
        grid.addWidget(self.mirror_cb, 1, 0)
        grid.addWidget(self.apply_btn, 1, 1, 1, 2)

        self.negative_cb.toggled.connect(self.neg_margin_spin.setEnabled)
        self.apply_btn.clicked.connect(self._on_apply_transforms)
        return group

    def _build_export_group(self, parent: QWidget) -> QWidget:
        box = QWidget(parent)
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 6, 0, 0)
        self.export_btn = QPushButton("Создать панель", box)
        self.export_btn.setMinimumHeight(46)
        self.export_btn.setMinimumWidth(140)
        font = self.export_btn.font()
        font.setBold(True)
        self.export_btn.setFont(font)
        self.export_btn.clicked.connect(self._on_export_panel)

        self.fiducials_cb = QCheckBox("Автореперы (Ø 0.5 мм)", box)
        self.fiducials_cb.setToolTip(
            "Добавить 4 опорных отверстия Ø 0.5 мм по углам панели "
            "и сохранить рядом Excellon-файл (.drl)"
        )
        self.fiducials_cb.toggled.connect(self._on_fiducials_changed)

        layout.addStretch(1)
        layout.addWidget(self.export_btn)
        layout.addWidget(self.fiducials_cb)
        layout.addStretch(1)
        return box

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
                "Загрузка Gerber",
                "Сначала выберите одну или несколько ячеек на сетке.",
            )
            return

        file_str, _ = QFileDialog.getOpenFileName(
            self,
            "Выберите Gerber-файл",
            str(self._last_dir),
            _GERBER_FILTER,
        )
        if not file_str:
            return

        path = Path(file_str)
        self._last_dir = path.parent
        self.load_gerber_into_selected(path)

    def load_gerber_into_selected(self, path: Path) -> bool:
        """Загрузить указанный Gerber-файл в выбранные ячейки и обновить UI."""
        try:
            source = self.model.load_file_to_selected(path)
        except (GerberLoadError, ValueError) as exc:
            QMessageBox.critical(self, "Ошибка загрузки Gerber", str(exc))
            return False

        self.canvas.fit_view()
        self._refresh_status()
        if source.warnings:
            self.hover_label.setText(
                f"Загружен {source.name} ({len(source.warnings)} предупрежд.)"
            )
        return True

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

    def _on_export_panel(self) -> None:
        if self.model.occupied_count == 0:
            QMessageBox.information(self, "Создать панель", "Панель пуста: загрузите Gerber.")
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
        saved_names = out_path.name
        if self.model.auto_fiducials:
            saved_names = f"{out_path.name} + {out_path.with_suffix('.drl').name}"
        self.hover_label.setText(
            f"Сохранено: {saved_names} ({layout.panel_width_mm:.2f} × "
            f"{layout.panel_height_mm:.2f} мм)"
        )
        return True

    def _on_cell_hovered(self, row: int, col: int) -> None:
        if row < 0 or col < 0:
            self._hover_pos = None
        else:
            self._hover_pos = (row, col)
        self._update_hover_label()

    def _update_hover_label(self) -> None:
        if self._hover_pos is None:
            self.hover_label.setText("")
            return
        row, col = self._hover_pos
        if not (0 <= row < self.model.rows and 0 <= col < self.model.cols):
            self.hover_label.setText("")
            return
        cell = self.model.cell_at(row, col)
        if cell.source is None:
            self.hover_label.setText(f"Ячейка [{row + 1}, {col + 1}]: пусто")
            return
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
            f"Ячейка [{row + 1}, {col + 1}]: {cell.source.name} "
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
            f"Выбрано: {len(self.model.selected)} | "
            f"Занято: {self.model.occupied_count} / {self.model.total_cells}"
        )
        self.export_btn.setEnabled(self.model.occupied_count > 0)
        self._update_hover_label()
