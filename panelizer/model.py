"""Модель панели: сетка ячеек, раскладка, выделение и экспорт."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from gerbonara import GerberFile

from .gerber_io import (
    FIDUCIAL_DIAMETER_MM,
    FIDUCIAL_MARGIN_MM,
    DrillHole,
    DrillSlot,
    DrillSource,
    GerberSource,
    detect_file_kind,
    export_panel_gerber,
    load_excellon_source,
    load_gerber_source,
    transform_cell_drill,
    write_panel_excellon,
)

__all__ = [
    "DEFAULT_EMPTY_CELL_MM",
    "CellPlacement",
    "CellState",
    "PanelLayout",
    "PanelModel",
]

DEFAULT_EMPTY_CELL_MM = 50.0


@dataclass(slots=True)
class CellState:
    """Содержимое и флаги преобразования одной ячейки сетки."""

    source: GerberSource | None = None
    drill: DrillSource | None = None
    negative: bool = False
    negative_margin_mm: float = 0.0
    mirror_x: bool = False

    @property
    def is_empty(self) -> bool:
        return self.source is None and self.drill is None

    @property
    def effective_width_mm(self) -> float:
        if self.source is not None:
            extra = 2.0 * self.negative_margin_mm if self.negative else 0.0
            return self.source.width_mm + extra
        if self.drill is not None:
            return self.drill.width_mm
        return 0.0

    @property
    def effective_height_mm(self) -> float:
        if self.source is not None:
            extra = 2.0 * self.negative_margin_mm if self.negative else 0.0
            return self.source.height_mm + extra
        if self.drill is not None:
            return self.drill.height_mm
        return 0.0


@dataclass(frozen=True, slots=True)
class CellPlacement:
    """Вычисленное положение ячейки и её содержимого в миллиметрах."""

    row: int
    col: int
    cell: CellState
    cell_x_mm: float
    cell_y_mm: float
    cell_w_mm: float
    cell_h_mm: float
    content_x_mm: float
    content_y_mm: float
    content_w_mm: float
    content_h_mm: float


@dataclass(frozen=True, slots=True)
class PanelLayout:
    """Геометрия всей сетки (или обрезанной области для экспорта) в мм.

    В координатах Gerber ось Y направлена вверх: строка 0 — верхняя,
    последняя строка — нижняя (y = 0).
    """

    rows: int
    cols: int
    col_widths_mm: tuple[float, ...]
    row_heights_mm: tuple[float, ...]
    col_x_mm: tuple[float, ...]
    row_y_mm: tuple[float, ...]
    placements: tuple[CellPlacement, ...]
    panel_width_mm: float
    panel_height_mm: float
    fiducials: tuple[tuple[float, float], ...] = ()


def _apply_fiducials(layout: PanelLayout) -> PanelLayout:
    if layout.panel_width_mm <= 0.0 or layout.panel_height_mm <= 0.0:
        return layout
    margin = FIDUCIAL_MARGIN_MM
    total_w = layout.panel_width_mm + 2.0 * margin
    total_h = layout.panel_height_mm + 2.0 * margin
    r = FIDUCIAL_DIAMETER_MM / 2.0
    fiducials = (
        (r, r),
        (total_w - r, r),
        (r, total_h - r),
        (total_w - r, total_h - r),
    )
    shifted = tuple(
        CellPlacement(
            row=pl.row,
            col=pl.col,
            cell=pl.cell,
            cell_x_mm=pl.cell_x_mm + margin,
            cell_y_mm=pl.cell_y_mm + margin,
            cell_w_mm=pl.cell_w_mm,
            cell_h_mm=pl.cell_h_mm,
            content_x_mm=pl.content_x_mm + margin,
            content_y_mm=pl.content_y_mm + margin,
            content_w_mm=pl.content_w_mm,
            content_h_mm=pl.content_h_mm,
        )
        for pl in layout.placements
    )
    return PanelLayout(
        rows=layout.rows,
        cols=layout.cols,
        col_widths_mm=layout.col_widths_mm,
        row_heights_mm=layout.row_heights_mm,
        col_x_mm=tuple(x + margin for x in layout.col_x_mm),
        row_y_mm=tuple(y + margin for y in layout.row_y_mm),
        placements=shifted,
        panel_width_mm=total_w,
        panel_height_mm=total_h,
        fiducials=fiducials,
    )


def _build_layout(
    rows: list[int],
    cols: list[int],
    col_widths: list[float],
    row_heights: list[float],
    gap_x_mm: float,
    gap_y_mm: float,
    cells: dict[tuple[int, int], CellState],
) -> PanelLayout:
    if not rows or not cols:
        return PanelLayout(
            rows=0,
            cols=0,
            col_widths_mm=(),
            row_heights_mm=(),
            col_x_mm=(),
            row_y_mm=(),
            placements=(),
            panel_width_mm=0.0,
            panel_height_mm=0.0,
        )

    col_x: list[float] = []
    cur_x = 0.0
    for idx, w in enumerate(col_widths):
        col_x.append(cur_x)
        cur_x += w
        if idx + 1 < len(col_widths):
            cur_x += gap_x_mm
    total_w = cur_x

    # Строка rows[0] — верхняя, rows[-1] — нижняя (y = 0 в Gerber).
    row_y: list[float] = [0.0] * len(rows)
    cur_y = 0.0
    for idx in range(len(rows) - 1, -1, -1):
        row_y[idx] = cur_y
        cur_y += row_heights[idx]
        if idx > 0:
            cur_y += gap_y_mm
    total_h = cur_y

    placements: list[CellPlacement] = []
    for r_idx, r in enumerate(rows):
        ch = row_heights[r_idx]
        cy = row_y[r_idx]
        for c_idx, c in enumerate(cols):
            cw = col_widths[c_idx]
            cx = col_x[c_idx]
            cell = cells.get((r, c), CellState())
            content_w = cell.effective_width_mm
            content_h = cell.effective_height_mm
            content_x = cx + (cw - content_w) / 2.0
            content_y = cy + (ch - content_h) / 2.0
            placements.append(
                CellPlacement(
                    row=r,
                    col=c,
                    cell=cell,
                    cell_x_mm=cx,
                    cell_y_mm=cy,
                    cell_w_mm=cw,
                    cell_h_mm=ch,
                    content_x_mm=content_x,
                    content_y_mm=content_y,
                    content_w_mm=content_w,
                    content_h_mm=content_h,
                )
            )

    return PanelLayout(
        rows=len(rows),
        cols=len(cols),
        col_widths_mm=tuple(col_widths),
        row_heights_mm=tuple(row_heights),
        col_x_mm=tuple(col_x),
        row_y_mm=tuple(row_y),
        placements=tuple(placements),
        panel_width_mm=total_w,
        panel_height_mm=total_h,
    )


class PanelModel:
    """Хранилище состояния панели и операции над ней."""

    def __init__(
        self,
        rows: int = 2,
        cols: int = 2,
        gap_x_mm: float = 2.0,
        gap_y_mm: float = 2.0,
    ) -> None:
        if rows < 1 or cols < 1:
            raise ValueError("число строк и столбцов должно быть >= 1")
        if gap_x_mm < 0.0 or gap_y_mm < 0.0:
            raise ValueError("зазор не может быть отрицательным")
        self.rows: int = rows
        self.cols: int = cols
        self.gap_x_mm: float = float(gap_x_mm)
        self.gap_y_mm: float = float(gap_y_mm)
        self.cells: dict[tuple[int, int], CellState] = {}
        self.selected: set[tuple[int, int]] = set()
        self.source_cache: dict[Path, GerberSource] = {}
        self.drill_cache: dict[Path, DrillSource] = {}
        self.auto_fiducials: bool = False
        self.export_drill: bool = False

    @property
    def has_drill(self) -> bool:
        return any(cell.drill is not None for cell in self.cells.values())

    @property
    def total_cells(self) -> int:
        return self.rows * self.cols

    @property
    def occupied_count(self) -> int:
        return sum(1 for cell in self.cells.values() if not cell.is_empty)

    def _check_bounds(self, row: int, col: int) -> None:
        if not (0 <= row < self.rows and 0 <= col < self.cols):
            raise IndexError(f"ячейка ({row}, {col}) вне сетки {self.rows}x{self.cols}")

    def cell_at(self, row: int, col: int) -> CellState:
        self._check_bounds(row, col)
        return self.cells.get((row, col), CellState())

    def set_grid(self, rows: int, cols: int) -> None:
        if rows < 1 or cols < 1:
            raise ValueError("число строк и столбцов должно быть >= 1")
        self.rows = rows
        self.cols = cols
        self.cells = {
            pos: cell for pos, cell in self.cells.items() if pos[0] < rows and pos[1] < cols
        }
        self.selected = {pos for pos in self.selected if pos[0] < rows and pos[1] < cols}

    def set_gaps(self, gap_x_mm: float, gap_y_mm: float) -> None:
        if gap_x_mm < 0.0 or gap_y_mm < 0.0:
            raise ValueError("зазор не может быть отрицательным")
        self.gap_x_mm = float(gap_x_mm)
        self.gap_y_mm = float(gap_y_mm)

    def set_auto_fiducials(self, enabled: bool) -> None:
        self.auto_fiducials = bool(enabled)

    def set_export_drill(self, enabled: bool) -> None:
        self.export_drill = bool(enabled)

    def toggle_select(self, row: int, col: int) -> bool:
        self._check_bounds(row, col)
        pos = (row, col)
        if pos in self.selected:
            self.selected.remove(pos)
            return False
        self.selected.add(pos)
        return True

    def set_selected(self, row: int, col: int, state: bool) -> None:
        self._check_bounds(row, col)
        pos = (row, col)
        if state:
            self.selected.add(pos)
        else:
            self.selected.discard(pos)

    def select_all(self) -> None:
        self.selected = {(r, c) for r in range(self.rows) for c in range(self.cols)}

    def clear_selection(self) -> None:
        self.selected.clear()

    def load_source(self, path: Path | str) -> GerberSource:
        """Загрузить Gerber-файл с кэшированием по абсолютному пути."""
        resolved = Path(path).resolve()
        cached = self.source_cache.get(resolved)
        if cached is not None:
            return cached
        source = load_gerber_source(resolved)
        self.source_cache[resolved] = source
        return source

    def load_drill_source(
        self,
        path: Path | str,
        *,
        reference_bbox_mm: tuple[float, float, float, float] | None = None,
    ) -> DrillSource:
        """Загрузить Excellon-файл с кэшированием по абсолютному пути."""
        resolved = Path(path).resolve()
        cached = self.drill_cache.get(resolved)
        if cached is not None:
            return cached
        drill = load_excellon_source(resolved, reference_bbox_mm=reference_bbox_mm)
        self.drill_cache[resolved] = drill
        return drill

    def _selected_reference_bbox_mm(self) -> tuple[float, float, float, float] | None:
        for pos in sorted(self.selected):
            cell = self.cells.get(pos)
            if cell is not None and cell.source is not None:
                s = cell.source
                return (
                    s.origin_x_mm,
                    s.origin_y_mm,
                    s.origin_x_mm + s.width_mm,
                    s.origin_y_mm + s.height_mm,
                )
        return None

    def load_file_to_selected(self, path: Path | str) -> GerberSource | DrillSource:
        """Загрузить Gerber или Excellon и разместить во всех выбранных ячейках."""
        if not self.selected:
            raise ValueError("не выбрано ни одной ячейки")
        file_path = Path(path)
        kind = detect_file_kind(file_path)
        if kind == "excellon":
            drill = self.load_drill_source(
                file_path,
                reference_bbox_mm=self._selected_reference_bbox_mm(),
            )
            for pos in self.selected:
                existing = self.cells.get(pos)
                if existing is None:
                    self.cells[pos] = CellState(drill=drill)
                else:
                    existing.drill = drill
            return drill

        source = self.load_source(file_path)
        for pos in self.selected:
            existing = self.cells.get(pos)
            if existing is None:
                self.cells[pos] = CellState(source=source)
            else:
                existing.source = source
        return source

    def load_files_to_selected(
        self,
        paths: Sequence[Path | str],
    ) -> list[GerberSource | DrillSource]:
        """Загрузить один или несколько файлов (Gerber + Excellon) в выбранные ячейки.

        Gerber-файлы загружаются первыми, чтобы у Excellon сразу был габарит платы
        для точного определения формата координат при неоднозначном заголовке.
        """
        if not self.selected:
            raise ValueError("не выбрано ни одной ячейки")
        if not paths:
            return []
        classified = [(Path(p), detect_file_kind(p)) for p in paths]
        ordered = [p for p, kind in classified if kind == "gerber"] + [
            p for p, kind in classified if kind == "excellon"
        ]
        loaded: list[GerberSource | DrillSource] = []
        for file_path in ordered:
            loaded.append(self.load_file_to_selected(file_path))
        return loaded

    def apply_transforms_to_selected(
        self,
        *,
        negative: bool,
        negative_margin_mm: float,
        mirror_x: bool,
    ) -> int:
        """Установить точные флаги преобразований для всех выбранных ячеек."""
        if negative_margin_mm < 0.0:
            raise ValueError("отступ негатива не может быть отрицательным")
        count = 0
        margin = float(negative_margin_mm)
        for pos in self.selected:
            cell = self.cells.get(pos)
            if cell is None:
                cell = CellState()
                self.cells[pos] = cell
            cell.negative = negative
            cell.negative_margin_mm = margin
            cell.mirror_x = mirror_x
            count += 1
        return count

    def clear_selected(self) -> int:
        """Удалить содержимое и сбросить флаги у всех выбранных ячеек."""
        cleared = 0
        for pos in self.selected:
            if pos in self.cells:
                if not self.cells[pos].is_empty:
                    cleared += 1
                del self.cells[pos]
        return cleared

    def compute_export_layout(self) -> PanelLayout:
        """Раскладка для экспорта: пустые крайние строки и столбцы обрезаются."""
        occupied = [pos for pos, cell in self.cells.items() if not cell.is_empty]
        if not occupied:
            return _build_layout([], [], [], [], self.gap_x_mm, self.gap_y_mm, self.cells)

        r_min = min(r for r, _ in occupied)
        r_max = max(r for r, _ in occupied)
        c_min = min(c for _, c in occupied)
        c_max = max(c for _, c in occupied)

        rows = list(range(r_min, r_max + 1))
        cols = list(range(c_min, c_max + 1))

        col_max_raw = [
            max(
                (
                    self.cells[(r, c)].effective_width_mm
                    for r in rows
                    if (r, c) in self.cells and not self.cells[(r, c)].is_empty
                ),
                default=0.0,
            )
            for c in cols
        ]
        row_max_raw = [
            max(
                (
                    self.cells[(r, c)].effective_height_mm
                    for c in cols
                    if (r, c) in self.cells and not self.cells[(r, c)].is_empty
                ),
                default=0.0,
            )
            for r in rows
        ]

        fallback_w = max(col_max_raw, default=DEFAULT_EMPTY_CELL_MM)
        fallback_h = max(row_max_raw, default=DEFAULT_EMPTY_CELL_MM)
        col_widths = [w if w > 0.0 else fallback_w for w in col_max_raw]
        row_heights = [h if h > 0.0 else fallback_h for h in row_max_raw]

        layout = _build_layout(
            rows, cols, col_widths, row_heights, self.gap_x_mm, self.gap_y_mm, self.cells
        )
        return _apply_fiducials(layout) if self.auto_fiducials else layout

    def compute_display_layout(self) -> PanelLayout:
        """Раскладка для рабочего поля: видны и кликабельны все rows x cols ячеек."""
        rows = list(range(self.rows))
        cols = list(range(self.cols))

        col_max_raw = [
            max(
                (
                    self.cells[(r, c)].effective_width_mm
                    for r in rows
                    if (r, c) in self.cells and not self.cells[(r, c)].is_empty
                ),
                default=0.0,
            )
            for c in cols
        ]
        row_max_raw = [
            max(
                (
                    self.cells[(r, c)].effective_height_mm
                    for c in cols
                    if (r, c) in self.cells and not self.cells[(r, c)].is_empty
                ),
                default=0.0,
            )
            for r in rows
        ]

        non_zero_w = [w for w in col_max_raw if w > 0.0]
        non_zero_h = [h for h in row_max_raw if h > 0.0]
        fallback_w = max(non_zero_w) if non_zero_w else DEFAULT_EMPTY_CELL_MM
        fallback_h = max(non_zero_h) if non_zero_h else DEFAULT_EMPTY_CELL_MM

        col_widths = [w if w > 0.0 else fallback_w for w in col_max_raw]
        row_heights = [h if h > 0.0 else fallback_h for h in row_max_raw]

        layout = _build_layout(
            rows, cols, col_widths, row_heights, self.gap_x_mm, self.gap_y_mm, self.cells
        )
        return _apply_fiducials(layout) if self.auto_fiducials else layout

    def collect_panel_drill(
        self,
        layout: PanelLayout,
    ) -> tuple[list[DrillHole], list[DrillSlot]]:
        """Собрать все отверстия и пазы панели (сверловка ячеек + автореперы)."""
        holes: list[DrillHole] = []
        slots: list[DrillSlot] = []
        if self.export_drill:
            for pl in layout.placements:
                cell = pl.cell
                if cell.drill is None:
                    continue
                if cell.source is not None:
                    ref_ox = cell.source.origin_x_mm
                    ref_oy = cell.source.origin_y_mm
                    ref_w = cell.source.width_mm
                    neg = cell.negative
                    neg_margin = cell.negative_margin_mm
                else:
                    ref_ox = cell.drill.origin_x_mm
                    ref_oy = cell.drill.origin_y_mm
                    ref_w = cell.drill.width_mm
                    neg = False
                    neg_margin = 0.0
                cell_holes, cell_slots = transform_cell_drill(
                    cell.drill,
                    ref_origin_x_mm=ref_ox,
                    ref_origin_y_mm=ref_oy,
                    ref_width_mm=ref_w,
                    mirror_x=cell.mirror_x,
                    negative=neg,
                    negative_margin_mm=neg_margin,
                    offset_x_mm=pl.content_x_mm,
                    offset_y_mm=pl.content_y_mm,
                )
                holes.extend(cell_holes)
                slots.extend(cell_slots)

        if self.auto_fiducials and layout.fiducials:
            for fx, fy in layout.fiducials:
                holes.append(DrillHole(x_mm=fx, y_mm=fy, diameter_mm=FIDUCIAL_DIAMETER_MM))

        return holes, slots

    def export_gerber(self, output_path: Path | str | None = None) -> GerberFile:
        """Экспортировать текущую панель в плоский RS-274X Gerber и (при наличии) Excellon."""
        layout = self.compute_export_layout()
        if not layout.placements:
            raise ValueError("панель пуста: нечего сохранять")
        panel = export_panel_gerber(
            layout.placements,
            output_path=output_path,
            fiducials=layout.fiducials,
        )
        if output_path is not None:
            holes, slots = self.collect_panel_drill(layout)
            if holes or slots:
                write_panel_excellon(
                    holes,
                    slots,
                    Path(output_path).with_suffix(".drl"),
                )
        return panel
