"""Тесты модели панели и расчёта раскладки."""

from __future__ import annotations

from pathlib import Path

import pytest
from gerbonara import GerberFile
from gerbonara import apertures as ap
from gerbonara import graphic_objects as go
from gerbonara.utils import MM

from panelizer.gerber_io import FIDUCIAL_DIAMETER_MM, FIDUCIAL_MARGIN_MM, GerberSource
from panelizer.model import DEFAULT_EMPTY_CELL_MM, CellState, PanelModel


def _make_source(name: str, w: float, h: float) -> GerberSource:
    line = go.Line(0.0, 0.0, w, h, ap.CircleAperture(0.1, unit=MM), unit=MM)
    return GerberSource(
        path=Path(f"virtual/{name}"),
        name=name,
        gerber=GerberFile(objects=[line], import_settings=None),
        width_mm=w,
        height_mm=h,
    )


class TestCellState:
    def test_effective_size_depends_on_negative_flag(self) -> None:
        src = _make_source("a.gbr", 20.0, 10.0)
        cell = CellState(source=src, negative=False, negative_margin_mm=2.5)
        assert cell.effective_width_mm == pytest.approx(20.0)
        assert cell.effective_height_mm == pytest.approx(10.0)

        cell.negative = True
        assert cell.effective_width_mm == pytest.approx(25.0)
        assert cell.effective_height_mm == pytest.approx(15.0)


class TestPanelModel:
    def test_invalid_init_params_rejected(self) -> None:
        with pytest.raises(ValueError):
            PanelModel(rows=0, cols=2)
        with pytest.raises(ValueError):
            PanelModel(rows=2, cols=0)
        with pytest.raises(ValueError):
            PanelModel(gap_x_mm=-1.0)
        with pytest.raises(ValueError):
            PanelModel(gap_y_mm=-0.1)

    def test_grid_resize_preserves_in_bounds_and_drops_out_of_bounds(self) -> None:
        model = PanelModel(rows=3, cols=3)
        s1 = _make_source("s1.gbr", 10.0, 10.0)
        s2 = _make_source("s2.gbr", 20.0, 20.0)
        model.cells[(0, 1)] = CellState(source=s1)
        model.cells[(2, 2)] = CellState(source=s2)
        model.selected = {(0, 1), (2, 2)}

        model.set_grid(2, 2)
        assert model.rows == 2 and model.cols == 2
        assert (0, 1) in model.cells
        assert (2, 2) not in model.cells
        assert model.selected == {(0, 1)}

        model.set_grid(4, 3)
        assert model.total_cells == 12
        assert (0, 1) in model.cells

    def test_toggle_and_bulk_selection(self) -> None:
        model = PanelModel(rows=2, cols=2)
        assert model.toggle_select(0, 0) is True
        assert (0, 0) in model.selected
        assert model.toggle_select(0, 0) is False
        assert (0, 0) not in model.selected

        model.select_all()
        assert len(model.selected) == 4
        model.clear_selection()
        assert model.selected == set()

        with pytest.raises(IndexError):
            model.toggle_select(2, 0)

    def test_apply_transforms_sets_exact_state_not_toggle(self) -> None:
        model = PanelModel(rows=2, cols=1)
        model.cells[(0, 0)] = CellState(
            source=_make_source("a.gbr", 10.0, 10.0),
            negative=True,
            negative_margin_mm=1.0,
            mirror_x=True,
        )
        model.cells[(1, 0)] = CellState(
            source=_make_source("b.gbr", 10.0, 10.0),
            negative=False,
            mirror_x=False,
        )
        model.select_all()

        # Повторное применение с теми же флагами не должно переключить их обратно.
        count = model.apply_transforms_to_selected(
            negative=True, negative_margin_mm=2.0, mirror_x=False
        )
        assert count == 2
        for r in (0, 1):
            cell = model.cell_at(r, 0)
            assert cell.negative is True
            assert cell.negative_margin_mm == pytest.approx(2.0)
            assert cell.mirror_x is False

        count2 = model.apply_transforms_to_selected(
            negative=True, negative_margin_mm=2.0, mirror_x=False
        )
        assert count2 == 2
        assert model.cell_at(0, 0).negative is True

    def test_clear_selected_removes_only_selected(self) -> None:
        model = PanelModel(rows=1, cols=2)
        model.cells[(0, 0)] = CellState(source=_make_source("a.gbr", 10.0, 10.0))
        model.cells[(0, 1)] = CellState(source=_make_source("b.gbr", 10.0, 10.0))
        model.set_selected(0, 0, True)

        cleared = model.clear_selected()
        assert cleared == 1
        assert model.cell_at(0, 0).is_empty
        assert not model.cell_at(0, 1).is_empty
        assert model.occupied_count == 1


class TestLayoutComputation:
    def test_empty_export_layout_is_zero(self) -> None:
        model = PanelModel(rows=2, cols=3)
        exp = model.compute_export_layout()
        assert exp.panel_width_mm == 0.0
        assert exp.panel_height_mm == 0.0
        assert exp.placements == ()

        disp = model.compute_display_layout()
        assert len(disp.placements) == 6
        assert disp.col_widths_mm == (DEFAULT_EMPTY_CELL_MM,) * 3

    def test_mixed_sizes_centering_and_y_orientation(self) -> None:
        model = PanelModel(rows=2, cols=2, gap_x_mm=3.0, gap_y_mm=4.0)
        small = _make_source("small.gbr", 10.0, 8.0)
        wide = _make_source("wide.gbr", 30.0, 12.0)
        tall = _make_source("tall.gbr", 16.0, 20.0)

        model.cells[(0, 0)] = CellState(source=small)  # верх-лево
        model.cells[(1, 0)] = CellState(source=wide)  # низ-лево
        model.cells[(0, 1)] = CellState(source=tall)  # верх-право

        layout = model.compute_export_layout()
        # col0 width = max(10, 30) = 30, col1 width = 16, gap_x = 3 -> 49
        # row0 height = max(8, 20) = 20, row1 height = 12, gap_y = 4 -> 36
        assert layout.col_widths_mm == pytest.approx((30.0, 16.0))
        assert layout.row_heights_mm == pytest.approx((20.0, 12.0))
        assert layout.panel_width_mm == pytest.approx(49.0)
        assert layout.panel_height_mm == pytest.approx(36.0)

        by_pos = {(p.row, p.col): p for p in layout.placements}

        # Строка 0 (верхняя) имеет Y = height(row1) + gap_y = 12 + 4 = 16
        p00 = by_pos[(0, 0)]
        assert p00.cell_x_mm == pytest.approx(0.0)
        assert p00.cell_y_mm == pytest.approx(16.0)
        assert p00.content_x_mm == pytest.approx(10.0)  # (30 - 10) / 2
        assert p00.content_y_mm == pytest.approx(22.0)  # 16 + (20 - 8) / 2

        # Строка 1 (нижняя) начинается с Y = 0
        p10 = by_pos[(1, 0)]
        assert p10.cell_x_mm == pytest.approx(0.0)
        assert p10.cell_y_mm == pytest.approx(0.0)

        # Столбец 1 начинается с X = 30 + 3 = 33
        p01 = by_pos[(0, 1)]
        assert p01.cell_x_mm == pytest.approx(33.0)
        assert p01.cell_y_mm == pytest.approx(16.0)

    def test_outer_empty_rows_and_cols_trimmed_on_export(self) -> None:
        model = PanelModel(rows=4, cols=4, gap_x_mm=2.0, gap_y_mm=2.0)
        a = _make_source("a.gbr", 10.0, 5.0)
        b = _make_source("b.gbr", 10.0, 5.0)
        model.cells[(1, 1)] = CellState(source=a)
        model.cells[(1, 3)] = CellState(source=b)

        exp = model.compute_export_layout()
        # Внешние строки 0,2,3 и столбец 0 обрезаны; внутренний пустой столбец 2 сохранён.
        assert exp.rows == 1
        assert exp.cols == 3
        assert exp.panel_width_mm == pytest.approx(10.0 + 2.0 + 10.0 + 2.0 + 10.0)
        assert exp.panel_height_mm == pytest.approx(5.0)

    def test_zero_gap_packs_tightly(self) -> None:
        model = PanelModel(rows=1, cols=2, gap_x_mm=0.0, gap_y_mm=0.0)
        a = _make_source("a.gbr", 12.5, 7.5)
        model.cells[(0, 0)] = CellState(source=a)
        model.cells[(0, 1)] = CellState(source=a)
        exp = model.compute_export_layout()
        assert exp.panel_width_mm == pytest.approx(25.0)
        assert exp.panel_height_mm == pytest.approx(7.5)

    def test_export_empty_panel_raises(self) -> None:
        model = PanelModel()
        with pytest.raises(ValueError, match="пуста"):
            model.export_gerber()

    def test_auto_fiducials_expand_panel_and_place_four_corners(self, tmp_path: Path) -> None:
        model = PanelModel(rows=2, cols=2, gap_x_mm=2.0, gap_y_mm=2.0)
        a = _make_source("a.gbr", 20.0, 10.0)
        model.cells[(0, 0)] = CellState(source=a)
        model.cells[(0, 1)] = CellState(source=a)

        model.set_auto_fiducials(False)
        plain = model.compute_export_layout()
        assert plain.fiducials == ()
        plain_gbr = tmp_path / "plain.gbr"
        model.export_gerber(plain_gbr)
        assert not plain_gbr.with_suffix(".drl").exists()

        model.set_auto_fiducials(True)
        exp = model.compute_export_layout()
        assert exp.panel_width_mm == pytest.approx(plain.panel_width_mm + 2.0 * FIDUCIAL_MARGIN_MM)
        assert exp.panel_height_mm == pytest.approx(
            plain.panel_height_mm + 2.0 * FIDUCIAL_MARGIN_MM
        )
        r = FIDUCIAL_DIAMETER_MM / 2.0
        expected_fids = (
            (r, r),
            (exp.panel_width_mm - r, r),
            (r, exp.panel_height_mm - r),
            (exp.panel_width_mm - r, exp.panel_height_mm - r),
        )
        assert len(exp.fiducials) == 4
        for got, want in zip(exp.fiducials, expected_fids, strict=True):
            assert got == pytest.approx(want)
        # Содержимое и ячейки сдвинуты внутрь на FIDUCIAL_MARGIN_MM по X и Y
        assert exp.placements[0].cell_x_mm == pytest.approx(
            plain.placements[0].cell_x_mm + FIDUCIAL_MARGIN_MM
        )
        assert exp.placements[0].cell_y_mm == pytest.approx(
            plain.placements[0].cell_y_mm + FIDUCIAL_MARGIN_MM
        )
        assert exp.placements[0].content_x_mm == pytest.approx(
            plain.placements[0].content_x_mm + FIDUCIAL_MARGIN_MM
        )
        assert exp.placements[0].content_y_mm == pytest.approx(
            plain.placements[0].content_y_mm + FIDUCIAL_MARGIN_MM
        )

        # Display layout тоже показывает 4 репера и сдвигает ячейки
        disp = model.compute_display_layout()
        assert len(disp.fiducials) == 4
        assert disp.col_x_mm[0] == pytest.approx(FIDUCIAL_MARGIN_MM)

        # Экспорт с включённым флагом создаёт .drl рядом с .gbr
        fid_gbr = tmp_path / "with_fid.gbr"
        model.export_gerber(fid_gbr)
        assert fid_gbr.exists()
        assert fid_gbr.with_suffix(".drl").exists()

    def test_auto_fiducials_on_empty_export_layout_stays_zero(self) -> None:
        model = PanelModel()
        model.set_auto_fiducials(True)
        exp = model.compute_export_layout()
        assert exp.panel_width_mm == 0.0
        assert exp.panel_height_mm == 0.0
        assert exp.fiducials == ()
