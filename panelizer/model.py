"""Модель панели: многослойные ячейки с общим габаритом, разбиением и экспортом."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from gerbonara import GerberFile

from .gerber_io import (
    FIDUCIAL_DIAMETER_MM,
    FIDUCIAL_MARGIN_MM,
    DrillHole,
    DrillSlot,
    DrillSource,
    GerberSource,
    export_panel_gerber,
    export_panel_profile_gerber,
    load_excellon_source,
    load_gerber_source,
    merge_drill_sources,
    transform_cell_drill,
    write_panel_excellon,
    write_panel_slots_excellon,
)
from .layers import ALL_LAYERS, LAYER_META, ImportTarget, LayerId, detect_import_target

__all__ = [
    "DEFAULT_EMPTY_CELL_MM",
    "CellId",
    "CellPath",
    "CellPlacement",
    "CellState",
    "LayerSettings",
    "PanelLayout",
    "PanelModel",
    "SplitAxis",
    "SplitNode",
    "format_cell_label",
    "make_cell_id",
    "parse_cell_id",
]

DEFAULT_EMPTY_CELL_MM = 50.0

CellPath = tuple[int, ...]
CellId = tuple[int, int] | tuple[int, int, CellPath]
SplitAxis = Literal["horizontal", "vertical"]


def make_cell_id(row: int, col: int, path: CellPath = ()) -> CellId:
    """Сформировать идентификатор листа; для неразбитых ячеек сохраняет (row, col)."""
    if not path:
        return (row, col)
    return (row, col, path)


def parse_cell_id(cid: CellId) -> tuple[int, int, CellPath]:
    """Разобрать идентификатор ячейки в (row, col, path)."""
    if len(cid) == 2:
        return cid[0], cid[1], ()
    return cid[0], cid[1], cid[2]


def format_cell_label(cid: CellId, *, separator: str = ", ") -> str:
    """Человекочитаемый номер ячейки (1-based) для интерфейса."""
    row, col, path = parse_cell_id(cid)
    base = f"{row + 1}{separator}{col + 1}"
    if not path:
        return base
    suffix = ".".join(str(bit + 1) for bit in path)
    return f"{base}·{suffix}"


@dataclass(slots=True)
class LayerSettings:
    """Флаги экспорта/предпросмотра для одного слоя панели.

    По умолчанию оба выключены: стандарт CAD/ALIS — вид сверху и позитив
    с корректными X2-атрибутами (%TF.FileFunction).
    """

    negative: bool = False
    mirror_x: bool = False


@dataclass(slots=True)
class SplitNode:
    """Узел двоичного дерева разбиения ячейки.

    axis == "horizontal": разрез горизонтальной линией (first — верх, second — низ).
    axis == "vertical":   разрез вертикальной линией (first — лево, second — право).
    None в ветке означает конечный лист.
    """

    axis: SplitAxis
    first: SplitNode | None = None
    second: SplitNode | None = None


@dataclass(slots=True)
class CellState:
    """Комплект слоёв одной ячейки (или подъячейки) с единым общим габаритом."""

    layers: dict[LayerId, GerberSource] = field(default_factory=dict)
    drill: DrillSource | None = None
    rotation_deg: int = 0

    @property
    def is_empty(self) -> bool:
        return not self.layers and self.drill is None

    def layer(self, layer_id: LayerId) -> GerberSource | None:
        return self.layers.get(layer_id)

    def unified_bounds_mm(self) -> tuple[float, float, float, float] | None:
        """Объединённый bbox (min_x, min_y, max_x, max_y) всех слоёв и сверловки ячейки."""
        min_x = math.inf
        min_y = math.inf
        max_x = -math.inf
        max_y = -math.inf

        for src in self.layers.values():
            min_x = min(min_x, src.origin_x_mm)
            min_y = min(min_y, src.origin_y_mm)
            max_x = max(max_x, src.origin_x_mm + src.width_mm)
            max_y = max(max_y, src.origin_y_mm + src.height_mm)

        if self.drill is not None:
            min_x = min(min_x, self.drill.origin_x_mm)
            min_y = min(min_y, self.drill.origin_y_mm)
            max_x = max(max_x, self.drill.origin_x_mm + self.drill.width_mm)
            max_y = max(max_y, self.drill.origin_y_mm + self.drill.height_mm)

        if not math.isfinite(min_x):
            return None
        return (min_x, min_y, max_x, max_y)

    def gerber_bounds_mm(self) -> tuple[float, float, float, float] | None:
        """Объединённый bbox только Gerber-слоёв (для подбора формата Excellon)."""
        if not self.layers:
            return None
        min_x = min(s.origin_x_mm for s in self.layers.values())
        min_y = min(s.origin_y_mm for s in self.layers.values())
        max_x = max(s.origin_x_mm + s.width_mm for s in self.layers.values())
        max_y = max(s.origin_y_mm + s.height_mm for s in self.layers.values())
        return (min_x, min_y, max_x, max_y)

    @property
    def origin_x_mm(self) -> float:
        bounds = self.unified_bounds_mm()
        return bounds[0] if bounds is not None else 0.0

    @property
    def origin_y_mm(self) -> float:
        bounds = self.unified_bounds_mm()
        return bounds[1] if bounds is not None else 0.0

    @property
    def raw_width_mm(self) -> float:
        bounds = self.unified_bounds_mm()
        return (bounds[2] - bounds[0]) if bounds is not None else 0.0

    @property
    def raw_height_mm(self) -> float:
        bounds = self.unified_bounds_mm()
        return (bounds[3] - bounds[1]) if bounds is not None else 0.0

    @property
    def effective_width_mm(self) -> float:
        if self.rotation_deg % 180 == 90:
            return self.raw_height_mm
        return self.raw_width_mm

    @property
    def effective_height_mm(self) -> float:
        if self.rotation_deg % 180 == 90:
            return self.raw_width_mm
        return self.raw_height_mm


@dataclass(frozen=True, slots=True)
class CellPlacement:
    """Вычисленное положение листа и его содержимого в миллиметрах."""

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
    path: CellPath = ()

    @property
    def cell_id(self) -> CellId:
        return make_cell_id(self.row, self.col, self.path)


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
            path=pl.path,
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


def _walk_leaves(row: int, col: int, node: SplitNode | None, path: CellPath) -> list[CellId]:
    if node is None:
        return [make_cell_id(row, col, path)]
    return _walk_leaves(row, col, node.first, (*path, 0)) + _walk_leaves(
        row, col, node.second, (*path, 1)
    )


def _has_occupied(
    row: int,
    col: int,
    node: SplitNode | None,
    path: CellPath,
    cells: dict[CellId, CellState],
) -> bool:
    if node is None:
        cell = cells.get(make_cell_id(row, col, path))
        return cell is not None and not cell.is_empty
    return _has_occupied(row, col, node.first, (*path, 0), cells) or _has_occupied(
        row, col, node.second, (*path, 1), cells
    )


def _measure_export(
    row: int,
    col: int,
    node: SplitNode | None,
    path: CellPath,
    cells: dict[CellId, CellState],
    gap_x_mm: float,
    gap_y_mm: float,
) -> tuple[float, float]:
    if node is None:
        cell = cells.get(make_cell_id(row, col, path))
        if cell is None or cell.is_empty:
            return (0.0, 0.0)
        return (cell.effective_width_mm, cell.effective_height_mm)

    w1, h1 = _measure_export(row, col, node.first, (*path, 0), cells, gap_x_mm, gap_y_mm)
    w2, h2 = _measure_export(row, col, node.second, (*path, 1), cells, gap_x_mm, gap_y_mm)
    has1 = w1 > 0.0 or h1 > 0.0
    has2 = w2 > 0.0 or h2 > 0.0
    if not has1 and not has2:
        return (0.0, 0.0)
    if has1 and not has2:
        return (w1, h1)
    if has2 and not has1:
        return (w2, h2)
    if node.axis == "horizontal":
        return (max(w1, w2), h1 + gap_y_mm + h2)
    return (w1 + gap_x_mm + w2, max(h1, h2))


def _place_export(
    row: int,
    col: int,
    node: SplitNode | None,
    path: CellPath,
    box_x: float,
    box_y: float,
    box_w: float,
    box_h: float,
    cells: dict[CellId, CellState],
    gap_x_mm: float,
    gap_y_mm: float,
    out: list[CellPlacement],
) -> None:
    if node is None:
        cell = cells.get(make_cell_id(row, col, path), CellState())
        if path and cell.is_empty:
            return
        content_w = cell.effective_width_mm
        content_h = cell.effective_height_mm
        content_x = box_x + (box_w - content_w) / 2.0
        content_y = box_y + (box_h - content_h) / 2.0
        out.append(
            CellPlacement(
                row=row,
                col=col,
                cell=cell,
                cell_x_mm=box_x,
                cell_y_mm=box_y,
                cell_w_mm=box_w,
                cell_h_mm=box_h,
                content_x_mm=content_x,
                content_y_mm=content_y,
                content_w_mm=content_w,
                content_h_mm=content_h,
                path=path,
            )
        )
        return

    w1, h1 = _measure_export(row, col, node.first, (*path, 0), cells, gap_x_mm, gap_y_mm)
    w2, h2 = _measure_export(row, col, node.second, (*path, 1), cells, gap_x_mm, gap_y_mm)
    has1 = w1 > 0.0 or h1 > 0.0
    has2 = w2 > 0.0 or h2 > 0.0
    if not has1 and not has2:
        return
    if has1 and not has2:
        _place_export(
            row, col, node.first, (*path, 0), box_x, box_y, box_w, box_h,
            cells, gap_x_mm, gap_y_mm, out,
        )
        return
    if has2 and not has1:
        _place_export(
            row, col, node.second, (*path, 1), box_x, box_y, box_w, box_h,
            cells, gap_x_mm, gap_y_mm, out,
        )
        return

    if node.axis == "horizontal":
        nat_w = max(w1, w2)
        nat_h = h1 + gap_y_mm + h2
        inner_x = box_x + (box_w - nat_w) / 2.0
        inner_y = box_y + (box_h - nat_h) / 2.0
        # В Gerber Y идёт вверх: second (низ) — снизу, first (верх) — сверху.
        _place_export(
            row, col, node.second, (*path, 1), inner_x, inner_y, nat_w, h2,
            cells, gap_x_mm, gap_y_mm, out,
        )
        _place_export(
            row, col, node.first, (*path, 0), inner_x, inner_y + h2 + gap_y_mm, nat_w, h1,
            cells, gap_x_mm, gap_y_mm, out,
        )
    else:
        nat_w = w1 + gap_x_mm + w2
        nat_h = max(h1, h2)
        inner_x = box_x + (box_w - nat_w) / 2.0
        inner_y = box_y + (box_h - nat_h) / 2.0
        _place_export(
            row, col, node.first, (*path, 0), inner_x, inner_y, w1, nat_h,
            cells, gap_x_mm, gap_y_mm, out,
        )
        _place_export(
            row, col, node.second, (*path, 1), inner_x + w1 + gap_x_mm, inner_y, w2, nat_h,
            cells, gap_x_mm, gap_y_mm, out,
        )


def _measure_display(
    row: int,
    col: int,
    node: SplitNode | None,
    path: CellPath,
    cells: dict[CellId, CellState],
    gap_x_mm: float,
    gap_y_mm: float,
) -> tuple[float, float]:
    if node is None:
        cell = cells.get(make_cell_id(row, col, path))
        if cell is None or cell.is_empty:
            return (0.0, 0.0)
        return (cell.effective_width_mm, cell.effective_height_mm)

    w1, h1 = _measure_display(row, col, node.first, (*path, 0), cells, gap_x_mm, gap_y_mm)
    w2, h2 = _measure_display(row, col, node.second, (*path, 1), cells, gap_x_mm, gap_y_mm)
    has1 = w1 > 0.0 or h1 > 0.0
    has2 = w2 > 0.0 or h2 > 0.0
    if not has1 and not has2:
        return (0.0, 0.0)
    if node.axis == "horizontal":
        if has1 and not has2:
            return (w1, h1 + gap_y_mm + h1)
        if has2 and not has1:
            return (w2, h2 + gap_y_mm + h2)
        return (max(w1, w2), h1 + gap_y_mm + h2)
    if has1 and not has2:
        return (w1 + gap_x_mm + w1, h1)
    if has2 and not has1:
        return (w2 + gap_x_mm + w2, h2)
    return (w1 + gap_x_mm + w2, max(h1, h2))


def _place_display(
    row: int,
    col: int,
    node: SplitNode | None,
    path: CellPath,
    box_x: float,
    box_y: float,
    box_w: float,
    box_h: float,
    cells: dict[CellId, CellState],
    gap_x_mm: float,
    gap_y_mm: float,
    out: list[CellPlacement],
) -> None:
    if node is None:
        cell = cells.get(make_cell_id(row, col, path), CellState())
        content_w = cell.effective_width_mm
        content_h = cell.effective_height_mm
        content_x = box_x + (box_w - content_w) / 2.0
        content_y = box_y + (box_h - content_h) / 2.0
        out.append(
            CellPlacement(
                row=row,
                col=col,
                cell=cell,
                cell_x_mm=box_x,
                cell_y_mm=box_y,
                cell_w_mm=box_w,
                cell_h_mm=box_h,
                content_x_mm=content_x,
                content_y_mm=content_y,
                content_w_mm=content_w,
                content_h_mm=content_h,
                path=path,
            )
        )
        return

    w1, h1 = _measure_display(row, col, node.first, (*path, 0), cells, gap_x_mm, gap_y_mm)
    w2, h2 = _measure_display(row, col, node.second, (*path, 1), cells, gap_x_mm, gap_y_mm)
    has1 = w1 > 0.0 or h1 > 0.0
    has2 = w2 > 0.0 or h2 > 0.0

    if node.axis == "horizontal":
        avail_h = max(0.0, box_h - gap_y_mm)
        if not has1 and not has2:
            b1_h = b2_h = avail_h / 2.0
            y2 = box_y
            y1 = box_y + b2_h + gap_y_mm
        else:
            if has1 and not has2:
                d1, d2 = h1, max(h1 * 0.65, 10.0)
            elif has2 and not has1:
                d1, d2 = max(h2 * 0.65, 10.0), h2
            else:
                d1, d2 = h1, h2
            total_d = d1 + d2
            if total_d <= avail_h + 1e-9:
                pad = (avail_h - total_d) / 2.0
                b1_h, b2_h = d1, d2
                y2 = box_y + pad
                y1 = y2 + b2_h + gap_y_mm
            else:
                scale = avail_h / total_d if total_d > 0.0 else 0.5
                b1_h, b2_h = d1 * scale, d2 * scale
                y2 = box_y
                y1 = box_y + b2_h + gap_y_mm
        _place_display(
            row, col, node.second, (*path, 1), box_x, y2, box_w, b2_h,
            cells, gap_x_mm, gap_y_mm, out,
        )
        _place_display(
            row, col, node.first, (*path, 0), box_x, y1, box_w, b1_h,
            cells, gap_x_mm, gap_y_mm, out,
        )
    else:
        avail_w = max(0.0, box_w - gap_x_mm)
        if not has1 and not has2:
            b1_w = b2_w = avail_w / 2.0
            x1 = box_x
            x2 = box_x + b1_w + gap_x_mm
        else:
            if has1 and not has2:
                d1, d2 = w1, max(w1 * 0.65, 10.0)
            elif has2 and not has1:
                d1, d2 = max(w2 * 0.65, 10.0), w2
            else:
                d1, d2 = w1, w2
            total_d = d1 + d2
            if total_d <= avail_w + 1e-9:
                pad = (avail_w - total_d) / 2.0
                b1_w, b2_w = d1, d2
                x1 = box_x + pad
                x2 = x1 + b1_w + gap_x_mm
            else:
                scale = avail_w / total_d if total_d > 0.0 else 0.5
                b1_w, b2_w = d1 * scale, d2 * scale
                x1 = box_x
                x2 = box_x + b1_w + gap_x_mm
        _place_display(
            row, col, node.first, (*path, 0), x1, box_y, b1_w, box_h,
            cells, gap_x_mm, gap_y_mm, out,
        )
        _place_display(
            row, col, node.second, (*path, 1), x2, box_y, b2_w, box_h,
            cells, gap_x_mm, gap_y_mm, out,
        )


def _compute_positions(
    col_widths: list[float],
    row_heights: list[float],
    gap_x_mm: float,
    gap_y_mm: float,
) -> tuple[list[float], list[float], float, float]:
    col_x: list[float] = []
    cur_x = 0.0
    for idx, w in enumerate(col_widths):
        col_x.append(cur_x)
        cur_x += w
        if idx + 1 < len(col_widths):
            cur_x += gap_x_mm
    total_w = cur_x

    row_y: list[float] = [0.0] * len(row_heights)
    cur_y = 0.0
    for idx in range(len(row_heights) - 1, -1, -1):
        row_y[idx] = cur_y
        cur_y += row_heights[idx]
        if idx > 0:
            cur_y += gap_y_mm
    total_h = cur_y
    return col_x, row_y, total_w, total_h


class PanelModel:
    """Хранилище состояния многослойной панели и операции над ней."""

    def __init__(
        self,
        rows: int = 1,
        cols: int = 1,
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
        self.splits: dict[tuple[int, int], SplitNode] = {}
        self.cells: dict[CellId, CellState] = {}
        self.selected: set[CellId] = set()
        self.source_cache: dict[Path, GerberSource] = {}
        self.drill_cache: dict[Path, DrillSource] = {}
        self.active_layer: LayerId = LayerId.COPPER_TOP
        self.layer_settings: dict[LayerId, LayerSettings] = {
            lid: LayerSettings() for lid in ALL_LAYERS
        }
        self.auto_fiducials: bool = False
        self.export_drill: bool = False
        self.export_profile: bool = False
        self.normalize_hatch: bool = True

    def all_leaf_ids(self) -> list[CellId]:
        leaves: list[CellId] = []
        for r in range(self.rows):
            for c in range(self.cols):
                leaves.extend(_walk_leaves(r, c, self.splits.get((r, c)), ()))
        return leaves

    def populated_layers(self) -> set[LayerId]:
        present: set[LayerId] = set()
        for cid in self.all_leaf_ids():
            cell = self.cells.get(cid)
            if cell is not None:
                present.update(cell.layers.keys())
        return present

    def set_active_layer(self, layer_id: LayerId) -> None:
        self.active_layer = layer_id

    def settings_for(self, layer_id: LayerId | None = None) -> LayerSettings:
        target = self.active_layer if layer_id is None else layer_id
        return self.layer_settings[target]

    def set_layer_settings(
        self,
        layer_id: LayerId,
        *,
        negative: bool,
        mirror_x: bool,
    ) -> None:
        st = self.layer_settings[layer_id]
        if layer_id == LayerId.PROFILE:
            st.negative = False
            st.mirror_x = False
            return
        st.negative = bool(negative)
        st.mirror_x = bool(mirror_x)

    def set_normalize_hatch(self, enabled: bool) -> None:
        self.normalize_hatch = bool(enabled)

    @property
    def has_drill(self) -> bool:
        return any(cell.drill is not None for cell in self.cells.values())

    @property
    def has_profile(self) -> bool:
        return any(LayerId.PROFILE in cell.layers for cell in self.cells.values())

    @property
    def total_cells(self) -> int:
        return len(self.all_leaf_ids())

    @property
    def occupied_count(self) -> int:
        return sum(
            1
            for cid in self.all_leaf_ids()
            if cid in self.cells and not self.cells[cid].is_empty
        )

    def _check_bounds(self, row: int, col: int) -> None:
        if not (0 <= row < self.rows and 0 <= col < self.cols):
            raise IndexError(f"ячейка ({row}, {col}) вне сетки {self.rows}x{self.cols}")

    def _resolve_node(self, row: int, col: int, path: CellPath) -> SplitNode | None:
        node = self.splits.get((row, col))
        for bit in path:
            if node is None:
                raise KeyError(f"подъячейка {make_cell_id(row, col, path)} не существует")
            node = node.first if bit == 0 else node.second
        return node

    def _check_leaf_id(self, cid: CellId) -> tuple[int, int, CellPath]:
        row, col, path = parse_cell_id(cid)
        self._check_bounds(row, col)
        if self._resolve_node(row, col, path) is not None:
            raise ValueError(f"ячейка {cid} уже разбита")
        return row, col, path

    def cell_at_id(self, cid: CellId) -> CellState:
        row, col, path = parse_cell_id(cid)
        self._check_bounds(row, col)
        return self.cells.get(make_cell_id(row, col, path), CellState())

    def cell_at(self, row: int, col: int, path: CellPath = ()) -> CellState:
        return self.cell_at_id(make_cell_id(row, col, path))

    def set_grid(self, rows: int, cols: int) -> None:
        if rows < 1 or cols < 1:
            raise ValueError("число строк и столбцов должно быть >= 1")
        self.rows = rows
        self.cols = cols
        self.splits = {
            pos: node for pos, node in self.splits.items() if pos[0] < rows and pos[1] < cols
        }
        self.cells = {
            cid: cell
            for cid, cell in self.cells.items()
            if parse_cell_id(cid)[0] < rows and parse_cell_id(cid)[1] < cols
        }
        self.selected = {
            cid
            for cid in self.selected
            if parse_cell_id(cid)[0] < rows and parse_cell_id(cid)[1] < cols
        }

    def set_gaps(self, gap_x_mm: float, gap_y_mm: float) -> None:
        if gap_x_mm < 0.0 or gap_y_mm < 0.0:
            raise ValueError("зазор не может быть отрицательным")
        self.gap_x_mm = float(gap_x_mm)
        self.gap_y_mm = float(gap_y_mm)

    def set_auto_fiducials(self, enabled: bool) -> None:
        self.auto_fiducials = bool(enabled)

    def set_export_drill(self, enabled: bool) -> None:
        self.export_drill = bool(enabled)

    def set_export_profile(self, enabled: bool) -> None:
        self.export_profile = bool(enabled)

    def split_cell(self, cid: CellId, axis: SplitAxis) -> tuple[CellId, CellId]:
        """Разбить лист по горизонтали (верх/низ) или вертикали (лево|право)."""
        row, col, path = self._check_leaf_id(cid)
        new_node = SplitNode(axis=axis)
        if not path:
            self.splits[(row, col)] = new_node
        else:
            parent = self._resolve_node(row, col, path[:-1])
            assert parent is not None
            if path[-1] == 0:
                parent.first = new_node
            else:
                parent.second = new_node

        canon_id = make_cell_id(row, col, path)
        child0 = make_cell_id(row, col, (*path, 0))
        child1 = make_cell_id(row, col, (*path, 1))
        existing = self.cells.pop(canon_id, None)
        if existing is not None:
            self.cells[child0] = existing
        self.selected.discard(canon_id)
        return child0, child1

    def merge_cell(self, cid: CellId) -> CellId:
        """Объединить родительский разрез, полностью очистив обе половины."""
        row, col, path = parse_cell_id(cid)
        self._check_bounds(row, col)
        if not path:
            raise ValueError("ячейка не разбита")
        parent_path = path[:-1]
        if not parent_path:
            if (row, col) not in self.splits:
                raise ValueError("ячейка не разбита")
            del self.splits[(row, col)]
        else:
            grandparent = self._resolve_node(row, col, parent_path[:-1])
            if grandparent is None:
                raise ValueError("родительский разрез не найден")
            if parent_path[-1] == 0:
                grandparent.first = None
            else:
                grandparent.second = None

        prefix_len = len(parent_path)
        self.cells = {
            k: v
            for k, v in self.cells.items()
            if not (
                parse_cell_id(k)[0] == row
                and parse_cell_id(k)[1] == col
                and parse_cell_id(k)[2][:prefix_len] == parent_path
            )
        }
        self.selected = {
            k
            for k in self.selected
            if not (
                parse_cell_id(k)[0] == row
                and parse_cell_id(k)[1] == col
                and parse_cell_id(k)[2][:prefix_len] == parent_path
            )
        }
        return make_cell_id(row, col, parent_path)

    def toggle_select_id(self, cid: CellId) -> bool:
        row, col, path = self._check_leaf_id(cid)
        canon = make_cell_id(row, col, path)
        if canon in self.selected:
            self.selected.remove(canon)
            return False
        self.selected.add(canon)
        return True

    def toggle_select(self, row: int, col: int, path: CellPath = ()) -> bool:
        return self.toggle_select_id(make_cell_id(row, col, path))

    def set_selected_id(self, cid: CellId, state: bool) -> None:
        row, col, path = self._check_leaf_id(cid)
        canon = make_cell_id(row, col, path)
        if state:
            self.selected.add(canon)
        else:
            self.selected.discard(canon)

    def set_selected(self, row: int, col: int, state: bool, path: CellPath = ()) -> None:
        self.set_selected_id(make_cell_id(row, col, path), state)

    def select_all(self) -> None:
        self.selected = set(self.all_leaf_ids())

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
        for cid in sorted(self.selected, key=lambda item: parse_cell_id(item)):
            cell = self.cells.get(cid)
            if cell is not None:
                bounds = cell.gerber_bounds_mm()
                if bounds is not None:
                    return bounds
        return None

    def assign_files_to_selected(
        self,
        assignments: Sequence[tuple[Path | str, ImportTarget]],
    ) -> list[GerberSource | DrillSource]:
        """Загрузить файлы по явно заданным слоям в выбранные ячейки.

        Сначала грузятся Gerber-слои, затем Excellon (чтобы сразу иметь общий bbox).
        Несколько файлов сверловки в одном пакете объединяются в один DrillSource.
        """
        if not self.selected:
            raise ValueError("не выбрано ни одной ячейки")

        gerber_items: list[tuple[Path, LayerId]] = []
        drill_paths: list[Path] = []
        for raw_path, target in assignments:
            if target == "skip":
                continue
            file_path = Path(raw_path)
            if target == "drill":
                drill_paths.append(file_path)
            else:
                gerber_items.append((file_path, target))

        loaded: list[GerberSource | DrillSource] = []
        for file_path, layer_id in gerber_items:
            source = self.load_source(file_path)
            for cid in self.selected:
                cell = self.cells.get(cid)
                if cell is None:
                    cell = CellState()
                    self.cells[cid] = cell
                cell.layers[layer_id] = source
            loaded.append(source)

        if drill_paths:
            ref_bbox = self._selected_reference_bbox_mm()
            drill_sources = [
                self.load_drill_source(dp, reference_bbox_mm=ref_bbox)
                for dp in drill_paths
            ]
            merged = merge_drill_sources(drill_sources)
            for cid in self.selected:
                cell = self.cells.get(cid)
                if cell is None:
                    cell = CellState()
                    self.cells[cid] = cell
                cell.drill = merged
            loaded.extend(drill_sources)

        return loaded

    def load_files_to_selected(
        self,
        paths: Sequence[Path | str],
        *,
        fallback_layer: LayerId | None = None,
    ) -> list[GerberSource | DrillSource]:
        """Автоматически определить слои и загрузить файлы в выбранные ячейки."""
        if not self.selected:
            raise ValueError("не выбрано ни одной ячейки")
        if not paths:
            return []
        default_layer = self.active_layer if fallback_layer is None else fallback_layer
        assignments: list[tuple[Path | str, ImportTarget]] = []
        for raw_path in paths:
            det = detect_import_target(raw_path)
            target = det.target
            if target == "skip" and det.source == "":
                target = default_layer
            assignments.append((raw_path, target))
        return self.assign_files_to_selected(assignments)

    def rotate_cell(self, cid: CellId, delta_deg: int = 90) -> int:
        """Повернуть содержимое занятой ячейки по часовой стрелке на шаг, кратный 90°."""
        if delta_deg % 90 != 0:
            raise ValueError(f"шаг поворота должен быть кратен 90° (получено {delta_deg}°)")
        row, col, path = self._check_leaf_id(cid)
        canon = make_cell_id(row, col, path)
        cell = self.cells.get(canon)
        if cell is None or cell.is_empty:
            return 0
        cell.rotation_deg = (cell.rotation_deg + delta_deg) % 360
        return cell.rotation_deg

    def rotate_selected(self, delta_deg: int = 90) -> int:
        """Повернуть все занятые выбранные ячейки; вернуть количество повёрнутых."""
        if delta_deg % 90 != 0:
            raise ValueError(f"шаг поворота должен быть кратен 90° (получено {delta_deg}°)")
        count = 0
        for cid in self.selected:
            cell = self.cells.get(cid)
            if cell is not None and not cell.is_empty:
                cell.rotation_deg = (cell.rotation_deg + delta_deg) % 360
                count += 1
        return count

    def clear_selected(self) -> int:
        """Удалить все слои и сверловку у всех выбранных ячеек."""
        cleared = 0
        for cid in self.selected:
            if cid in self.cells:
                if not self.cells[cid].is_empty:
                    cleared += 1
                del self.cells[cid]
        return cleared

    def compute_export_layout(self) -> PanelLayout:
        """Раскладка для экспорта: единый union-габарит ячеек, обрезка крайних пустых."""
        occupied_slots = [
            (r, c)
            for r in range(self.rows)
            for c in range(self.cols)
            if _has_occupied(r, c, self.splits.get((r, c)), (), self.cells)
        ]
        if not occupied_slots:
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

        r_min = min(r for r, _ in occupied_slots)
        r_max = max(r for r, _ in occupied_slots)
        c_min = min(c for _, c in occupied_slots)
        c_max = max(c for _, c in occupied_slots)

        rows = list(range(r_min, r_max + 1))
        cols = list(range(c_min, c_max + 1))

        sizes: dict[tuple[int, int], tuple[float, float]] = {
            (r, c): _measure_export(
                r, c, self.splits.get((r, c)), (), self.cells, self.gap_x_mm, self.gap_y_mm
            )
            for r in rows
            for c in cols
        }
        col_max_raw = [max((sizes[(r, c)][0] for r in rows), default=0.0) for c in cols]
        row_max_raw = [max((sizes[(r, c)][1] for c in cols), default=0.0) for r in rows]

        fallback_w = max(col_max_raw, default=DEFAULT_EMPTY_CELL_MM)
        fallback_h = max(row_max_raw, default=DEFAULT_EMPTY_CELL_MM)
        col_widths = [w if w > 0.0 else fallback_w for w in col_max_raw]
        row_heights = [h if h > 0.0 else fallback_h for h in row_max_raw]

        col_x, row_y, total_w, total_h = _compute_positions(
            col_widths, row_heights, self.gap_x_mm, self.gap_y_mm
        )
        placements: list[CellPlacement] = []
        for r_idx, r in enumerate(rows):
            ch = row_heights[r_idx]
            cy = row_y[r_idx]
            for c_idx, c in enumerate(cols):
                cw = col_widths[c_idx]
                cx = col_x[c_idx]
                _place_export(
                    r, c, self.splits.get((r, c)), (), cx, cy, cw, ch,
                    self.cells, self.gap_x_mm, self.gap_y_mm, placements,
                )

        layout = PanelLayout(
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
        return _apply_fiducials(layout) if self.auto_fiducials else layout

    def compute_display_layout(self) -> PanelLayout:
        """Раскладка для рабочего поля: видны и кликабельны все листья."""
        rows = list(range(self.rows))
        cols = list(range(self.cols))

        sizes: dict[tuple[int, int], tuple[float, float]] = {
            (r, c): _measure_display(
                r, c, self.splits.get((r, c)), (), self.cells, self.gap_x_mm, self.gap_y_mm
            )
            for r in rows
            for c in cols
        }
        col_max_raw = [max((sizes[(r, c)][0] for r in rows), default=0.0) for c in cols]
        row_max_raw = [max((sizes[(r, c)][1] for c in cols), default=0.0) for r in rows]

        non_zero_w = [w for w in col_max_raw if w > 0.0]
        non_zero_h = [h for h in row_max_raw if h > 0.0]
        fallback_w = max(non_zero_w) if non_zero_w else DEFAULT_EMPTY_CELL_MM
        fallback_h = max(non_zero_h) if non_zero_h else DEFAULT_EMPTY_CELL_MM

        col_widths = [w if w > 0.0 else fallback_w for w in col_max_raw]
        row_heights = [h if h > 0.0 else fallback_h for h in row_max_raw]

        col_x, row_y, total_w, total_h = _compute_positions(
            col_widths, row_heights, self.gap_x_mm, self.gap_y_mm
        )
        placements: list[CellPlacement] = []
        for r_idx, r in enumerate(rows):
            ch = row_heights[r_idx]
            cy = row_y[r_idx]
            for c_idx, c in enumerate(cols):
                cw = col_widths[c_idx]
                cx = col_x[c_idx]
                _place_display(
                    r, c, self.splits.get((r, c)), (), cx, cy, cw, ch,
                    self.cells, self.gap_x_mm, self.gap_y_mm, placements,
                )

        layout = PanelLayout(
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
        return _apply_fiducials(layout) if self.auto_fiducials else layout

    def collect_panel_drill(
        self,
        layout: PanelLayout,
    ) -> tuple[list[DrillHole], list[DrillSlot]]:
        """Собрать единую сверловку панели (вид сверху, только при export_drill=True)."""
        if not self.export_drill:
            return [], []

        holes: list[DrillHole] = []
        slots: list[DrillSlot] = []
        for pl in layout.placements:
            cell = pl.cell
            if cell.drill is None:
                continue
            cell_holes, cell_slots = transform_cell_drill(
                cell.drill,
                ref_origin_x_mm=cell.origin_x_mm,
                ref_origin_y_mm=cell.origin_y_mm,
                ref_width_mm=cell.raw_width_mm,
                ref_height_mm=cell.raw_height_mm,
                rotation_deg=cell.rotation_deg,
                offset_x_mm=pl.content_x_mm,
                offset_y_mm=pl.content_y_mm,
            )
            holes.extend(cell_holes)
            slots.extend(cell_slots)

        if self.auto_fiducials and layout.fiducials:
            for fx, fy in layout.fiducials:
                holes.append(DrillHole(x_mm=fx, y_mm=fy, diameter_mm=FIDUCIAL_DIAMETER_MM))

        return holes, slots

    def export_layer_gerber(
        self,
        layer_id: LayerId,
        output_path: Path | str | None = None,
    ) -> GerberFile:
        """Экспортировать один указанный слой панели в RS-274X с X2-атрибутами."""
        layout = self.compute_export_layout()
        if not layout.placements:
            raise ValueError("панель пуста: нечего сохранять")
        if layer_id == LayerId.PROFILE:
            return export_panel_profile_gerber(
                layout.placements,
                output_path=output_path,
            )
        st = self.layer_settings[layer_id]
        return export_panel_gerber(
            layout.placements,
            output_path=output_path,
            layer_id=layer_id,
            negative=st.negative,
            mirror_x=st.mirror_x,
            panel_width_mm=layout.panel_width_mm,
            fiducials=layout.fiducials,
            normalize_hatch=self.normalize_hatch,
        )

    def export_bundle(self, base_path: Path | str) -> list[Path]:
        """Сохранить все заполненные слои (<имя>_<слой>.gbr) и один <имя>.drl."""
        layout = self.compute_export_layout()
        if not layout.placements:
            raise ValueError("панель пуста: нечего сохранять")

        target = Path(base_path)
        folder = target.parent
        folder.mkdir(parents=True, exist_ok=True)
        stem = target.stem if target.suffix.lower() in (".gbr", ".drl") else target.name

        populated = self.populated_layers()
        written: list[Path] = []
        for layer_id in ALL_LAYERS:
            if layer_id == LayerId.PROFILE or layer_id not in populated:
                continue
            meta = LAYER_META[layer_id]
            out_gbr = folder / f"{stem}_{meta.file_suffix}.gbr"
            st = self.layer_settings[layer_id]
            export_panel_gerber(
                layout.placements,
                output_path=out_gbr,
                layer_id=layer_id,
                negative=st.negative,
                mirror_x=st.mirror_x,
                panel_width_mm=layout.panel_width_mm,
                fiducials=layout.fiducials,
                normalize_hatch=self.normalize_hatch,
            )
            written.append(out_gbr)

        if self.export_profile:
            out_profile = folder / f"{stem}_{LAYER_META[LayerId.PROFILE].file_suffix}.gbr"
            export_panel_profile_gerber(layout.placements, output_path=out_profile)
            written.append(out_profile)

        holes, slots = self.collect_panel_drill(layout)
        if holes:
            out_drl = folder / f"{stem}.drl"
            write_panel_excellon(holes, out_drl)
            written.append(out_drl)
        if slots:
            out_slots = folder / f"{stem}_slots.drl"
            write_panel_slots_excellon(slots, out_slots)
            written.append(out_slots)

        return written
