"""Тесты многослойной модели панели, общего bbox, разбиения и совместимости с ALIS."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from gerbonara import ExcellonFile, GerberFile
from gerbonara import apertures as ap
from gerbonara import graphic_objects as go
from gerbonara.utils import MM

from panelizer.gerber_io import (
    FIDUCIAL_DIAMETER_MM,
    FIDUCIAL_MARGIN_MM,
    DrillHole,
    DrillSource,
    GerberSource,
)
from panelizer.layers import LayerId
from panelizer.model import DEFAULT_EMPTY_CELL_MM, CellState, PanelModel

ROOT = Path(__file__).resolve().parent.parent
MULTI = ROOT / "samples" / "Multi"
ALIS_PC = Path(r"d:\My\Temp\Python\ALIS\PC")
EXCELLON_TO_GCODE = Path(r"D:\My\Temp\Python\ExcellonToG-Code")


def _make_source(
    name: str,
    w: float,
    h: float,
    *,
    ox: float = 0.0,
    oy: float = 0.0,
) -> GerberSource:
    line = go.Line(0.0, 0.0, w, h, ap.CircleAperture(0.1, unit=MM), unit=MM)
    return GerberSource(
        path=Path(f"virtual/{name}"),
        name=name,
        gerber=GerberFile(objects=[line], import_settings=None),
        width_mm=w,
        height_mm=h,
        origin_x_mm=ox,
        origin_y_mm=oy,
    )


class TestCellState:
    def test_unified_bounds_is_union_of_all_layers_and_drill(self) -> None:
        top = _make_source("top.gbr", 50.0, 40.0, ox=10.0, oy=20.0)
        mask = _make_source("mask.gbr", 44.0, 34.0, ox=13.0, oy=23.0)
        bot = _make_source("bot.gbr", 46.0, 36.0, ox=12.0, oy=22.0)
        cell = CellState(
            layers={
                LayerId.COPPER_TOP: top,
                LayerId.MASK_TOP: mask,
                LayerId.COPPER_BOT: bot,
            },
            drill=DrillSource(
                path=Path("d.drl"),
                name="d.drl",
                holes=(DrillHole(62.0, 25.0, 2.0),),
                slots=(),
                origin_x_mm=61.0,
                origin_y_mm=24.0,
                width_mm=2.0,
                height_mm=2.0,
            ),
        )
        assert cell.unified_bounds_mm() == pytest.approx((10.0, 20.0, 63.0, 60.0))
        assert cell.effective_width_mm == pytest.approx(53.0)
        assert cell.effective_height_mm == pytest.approx(40.0)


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

    def test_layer_settings_default_top_positive_and_isolated(self) -> None:
        model = PanelModel()
        for lid in model.layer_settings:
            assert model.layer_settings[lid].negative is False
            assert model.layer_settings[lid].mirror_x is False

        model.set_layer_settings(LayerId.MASK_TOP, negative=True, mirror_x=False)
        model.set_layer_settings(LayerId.COPPER_BOT, negative=False, mirror_x=True)
        assert model.settings_for(LayerId.MASK_TOP).negative is True
        assert model.settings_for(LayerId.COPPER_TOP).negative is False
        assert model.settings_for(LayerId.COPPER_BOT).mirror_x is True
        assert model.settings_for(LayerId.MASK_BOT).mirror_x is False

    def test_grid_resize_preserves_in_bounds_and_drops_out_of_bounds(self) -> None:
        model = PanelModel(rows=3, cols=3)
        s1 = _make_source("s1.gbr", 10.0, 10.0)
        s2 = _make_source("s2.gbr", 20.0, 20.0)
        model.cells[(0, 1)] = CellState(layers={LayerId.COPPER_TOP: s1})
        model.cells[(2, 2)] = CellState(layers={LayerId.COPPER_TOP: s2})
        model.selected = {(0, 1), (2, 2)}

        model.set_grid(2, 2)
        assert model.rows == 2 and model.cols == 2
        assert (0, 1) in model.cells
        assert (2, 2) not in model.cells
        assert model.selected == {(0, 1)}

    def test_toggle_and_bulk_selection(self) -> None:
        model = PanelModel(rows=2, cols=2)
        assert model.toggle_select(0, 0) is True
        assert model.toggle_select(0, 0) is False
        model.select_all()
        assert len(model.selected) == 4
        model.clear_selection()
        assert model.selected == set()
        with pytest.raises(IndexError):
            model.toggle_select(2, 0)

    def test_clear_selected_removes_all_layers_and_drill(self) -> None:
        model = PanelModel(rows=1, cols=2)
        model.cells[(0, 0)] = CellState(
            layers={LayerId.COPPER_TOP: _make_source("a.gbr", 10.0, 10.0)},
            drill=DrillSource(
                path=Path("a.drl"),
                name="a.drl",
                holes=(DrillHole(1.0, 1.0, 0.5),),
                slots=(),
                origin_x_mm=0.75,
                origin_y_mm=0.75,
                width_mm=0.5,
                height_mm=0.5,
            ),
        )
        model.cells[(0, 1)] = CellState(
            layers={LayerId.COPPER_TOP: _make_source("b.gbr", 10.0, 10.0)}
        )
        model.set_selected(0, 0, True)
        assert model.clear_selected() == 1
        assert model.cell_at(0, 0).is_empty
        assert model.has_drill is False
        assert not model.cell_at(0, 1).is_empty


class TestLayoutAndSplitting:
    def test_empty_export_layout_is_zero(self) -> None:
        model = PanelModel(rows=2, cols=3)
        exp = model.compute_export_layout()
        assert exp.panel_width_mm == 0.0
        assert exp.panel_height_mm == 0.0
        disp = model.compute_display_layout()
        assert len(disp.placements) == 6
        assert disp.col_widths_mm == (DEFAULT_EMPTY_CELL_MM,) * 3

    def test_mixed_sizes_centering_and_outer_trim(self) -> None:
        model = PanelModel(rows=2, cols=2, gap_x_mm=3.0, gap_y_mm=4.0)
        model.cells[(0, 0)] = CellState(
            layers={LayerId.COPPER_TOP: _make_source("small.gbr", 10.0, 8.0)}
        )
        model.cells[(1, 0)] = CellState(
            layers={LayerId.COPPER_TOP: _make_source("wide.gbr", 30.0, 12.0)}
        )
        model.cells[(0, 1)] = CellState(
            layers={LayerId.COPPER_TOP: _make_source("tall.gbr", 16.0, 20.0)}
        )
        layout = model.compute_export_layout()
        assert layout.panel_width_mm == pytest.approx(49.0)
        assert layout.panel_height_mm == pytest.approx(36.0)
        by_pos = {(p.row, p.col): p for p in layout.placements}
        assert by_pos[(0, 0)].content_x_mm == pytest.approx(10.0)
        assert by_pos[(0, 0)].content_y_mm == pytest.approx(22.0)

    def test_split_horizontal_recursive_and_merge_clears_both(self) -> None:
        model = PanelModel(rows=1, cols=2, gap_x_mm=2.0, gap_y_mm=2.0)
        model.cells[(0, 0)] = CellState(
            layers={LayerId.COPPER_TOP: _make_source("big.gbr", 100.0, 80.0)}
        )
        top_id, bot_id = model.split_cell((0, 1), "horizontal")
        model.cells[top_id] = CellState(
            layers={LayerId.COPPER_TOP: _make_source("s1.gbr", 40.0, 35.0)}
        )
        model.cells[bot_id] = CellState(
            layers={LayerId.COPPER_TOP: _make_source("s2.gbr", 40.0, 35.0)}
        )
        exp = model.compute_export_layout()
        assert exp.panel_width_mm == pytest.approx(142.0)
        assert exp.panel_height_mm == pytest.approx(80.0)
        by_id = {pl.cell_id: pl for pl in exp.placements}
        assert by_id[bot_id].content_y_mm == pytest.approx(4.0)
        assert by_id[top_id].content_y_mm == pytest.approx(41.0)

        model.merge_cell(top_id)
        assert model.total_cells == 2
        assert model.cell_at(0, 1).is_empty

    def test_asymmetric_top_bot_keep_exact_zero_drift(self, tmp_path: Path) -> None:
        """Симуляция KiCAD 555: Top и Bot сдвинуты и отличаются на 3.7 мм."""
        top = _make_source("top.gbr", 44.3, 46.9, ox=10.0, oy=10.0)
        bot = _make_source("bot.gbr", 40.6, 43.2, ox=11.8, oy=11.9)
        mask = _make_source("mask.gbr", 38.0, 40.0, ox=13.0, oy=13.0)

        model = PanelModel(rows=1, cols=2, gap_x_mm=2.0, gap_y_mm=2.0)
        model.set_auto_fiducials(True)
        model.cells[(0, 0)] = CellState(
            layers={LayerId.COPPER_TOP: top, LayerId.COPPER_BOT: bot, LayerId.MASK_TOP: mask}
        )
        model.cells[(0, 1)] = CellState(
            layers={LayerId.COPPER_TOP: top, LayerId.COPPER_BOT: bot, LayerId.MASK_TOP: mask}
        )
        written = model.export_bundle(tmp_path / "asym")
        assert len(written) == 3

        # Все 3 слоя имеют одинаковые 4 угловых репера -> идентичный габарит 0.0000 мм
        exp_w = 2.0 * 44.3 + 2.0 + 2.0 * FIDUCIAL_MARGIN_MM
        exp_h = 46.9 + 2.0 * FIDUCIAL_MARGIN_MM
        for path in written:
            bb = GerberFile.open(str(path)).bounding_box(unit=MM)
            assert bb is not None
            assert (bb[1][0] - bb[0][0]) == pytest.approx(exp_w, abs=0.001)
            assert (bb[1][1] - bb[0][1]) == pytest.approx(exp_h, abs=0.001)

    def test_manual_layer_mirror_flips_entire_panel(self, tmp_path: Path) -> None:
        left_src = _make_source("left.gbr", 10.0, 10.0, ox=0.0, oy=0.0)
        right_src = _make_source("right.gbr", 30.0, 10.0, ox=0.0, oy=0.0)
        model = PanelModel(rows=1, cols=2, gap_x_mm=2.0, gap_y_mm=2.0)
        model.cells[(0, 0)] = CellState(layers={LayerId.COPPER_BOT: left_src})
        model.cells[(0, 1)] = CellState(layers={LayerId.COPPER_BOT: right_src})
        model.set_layer_settings(LayerId.COPPER_BOT, negative=False, mirror_x=True)

        out = tmp_path / "mir_bot.gbr"
        model.export_layer_gerber(LayerId.COPPER_BOT, out)
        # Ширина панели 10 + 2 + 30 = 42; с учётом полуширины штриха 0.05 -> [-0.05..42.05]
        bb = GerberFile.open(str(out)).bounding_box(unit=MM)
        assert bb is not None
        assert bb[0][0] == pytest.approx(-0.05, abs=0.01)
        assert bb[1][0] == pytest.approx(42.05, abs=0.01)
        # Первый объект (линия 0..10 на левой плате) должен оказаться в [32..42]
        line = GerberFile.open(str(out)).objects[0]
        assert min(line.x1, line.x2) == pytest.approx(32.0, abs=0.01)
        assert max(line.x1, line.x2) == pytest.approx(42.0, abs=0.01)

    def test_cell_rotation_swaps_dimensions_and_rotates_all(self) -> None:
        model = PanelModel()
        assert model.rows == 1 and model.cols == 1
        top = _make_source("top.gbr", 30.0, 10.0, ox=5.0, oy=2.0)
        model.cells[(0, 0)] = CellState(layers={LayerId.COPPER_TOP: top})
        assert model.rotate_cell((0, 0), 90) == 90
        cell = model.cell_at(0, 0)
        assert (cell.raw_width_mm, cell.raw_height_mm) == pytest.approx((30.0, 10.0))
        assert (cell.effective_width_mm, cell.effective_height_mm) == pytest.approx((10.0, 30.0))
        assert model.rotate_cell((0, 0), 90) == 180
        assert (cell.effective_width_mm, cell.effective_height_mm) == pytest.approx((30.0, 10.0))
        assert model.rotate_cell((0, 0), -90) == 90
        assert model.rotate_cell((0, 0), 270) == 0

    def test_bundle_without_slots_does_not_create_slots_file(self, tmp_path: Path) -> None:
        model = PanelModel(rows=1, cols=1)
        model.set_export_drill(True)
        model.set_selected(0, 0, True)
        model.load_files_to_selected(sorted(p for p in MULTI.glob("Motor_driver*") if p.is_file()))
        written = model.export_bundle(tmp_path / "no_slots")
        names = {p.name for p in written}
        assert "no_slots.drl" in names
        assert "no_slots_slots.drl" not in names
        assert not (tmp_path / "no_slots_slots.drl").exists()

    def test_multi_samples_bundle_exact_alis_alignment(self, tmp_path: Path) -> None:
        """Сквозная проверка 3 реальных плат из samples/Multi (поворот, слоты, реперы)."""
        model = PanelModel(rows=1, cols=2, gap_x_mm=2.0, gap_y_mm=2.0)
        model.set_auto_fiducials(True)
        model.set_export_drill(True)

        def group(prefix: str) -> list[Path]:
            return sorted(p for p in MULTI.glob(f"{prefix}*") if p.is_file())

        # Слева — HLDI (со слотами, поворот 90°), справа (разбито верх/низ) — Carriage (180°) и Motor_driver (270°)
        model.set_selected(0, 0, True)
        model.load_files_to_selected(group("HLDI"))
        model.rotate_cell((0, 0), 90)
        model.clear_selection()

        top_id, bot_id = model.split_cell((0, 1), "horizontal")
        model.set_selected_id(top_id, True)
        model.load_files_to_selected(group("Carriage"))
        model.rotate_cell(top_id, 180)
        model.clear_selection()

        model.set_selected_id(bot_id, True)
        model.load_files_to_selected(group("Motor_driver"))
        model.rotate_cell(bot_id, 270)
        model.clear_selection()

        assert model.populated_layers() == {
            LayerId.COPPER_TOP,
            LayerId.COPPER_BOT,
            LayerId.MASK_TOP,
            LayerId.MASK_BOT,
        }

        written = model.export_bundle(tmp_path / "multi_panel")
        gbr_files = sorted(p for p in written if p.suffix == ".gbr")
        drl_files = sorted(p for p in written if p.suffix == ".drl")
        assert len(gbr_files) == 4
        assert [p.name for p in drl_files] == ["multi_panel.drl", "multi_panel_slots.drl"]
        holes_path, slots_path = drl_files

        layout = model.compute_export_layout()
        # Все 4 выходных слоя имеют ИДЕНТИЧНЫЙ габарит W x H!
        for gbr in gbr_files:
            bb = GerberFile.open(str(gbr)).bounding_box(unit=MM)
            assert bb is not None
            assert bb[0][0] == pytest.approx(0.0, abs=0.01)
            assert bb[0][1] == pytest.approx(0.0, abs=0.01)
            assert (bb[1][0] - bb[0][0]) == pytest.approx(layout.panel_width_mm, abs=0.01)
            assert (bb[1][1] - bb[0][1]) == pytest.approx(layout.panel_height_mm, abs=0.01)

        expected_hole_count = sum(
            len(cell.drill.holes)
            for cell in model.cells.values()
            if cell.drill is not None
        ) + 4
        expected_slot_count = sum(
            len(cell.drill.slots)
            for cell in model.cells.values()
            if cell.drill is not None
        )
        assert expected_slot_count == 3

        # Круглые отверстия — без G85 и со всеми 4 реперами
        holes_text = holes_path.read_text(encoding="utf-8")
        assert "G85" not in holes_text
        ex_holes = ExcellonFile.open(str(holes_path))
        assert len(ex_holes.objects) == expected_hole_count

        # Слоты — отдельный файл G00/M15/G01/M16 без реперов и без G85
        slots_text = slots_path.read_text(encoding="utf-8")
        assert "G85" not in slots_text
        assert "M15" in slots_text and "M16" in slots_text
        ex_slots = ExcellonFile.open(str(slots_path))
        assert len(ex_slots.objects) == expected_slot_count

        # Проверяем, что 4 угловых репера в .drl совпадают с углами панели
        r = FIDUCIAL_DIAMETER_MM / 2.0
        hole_pts = {
            (round(float(o.x), 3), round(float(o.y), 3))
            for o in ex_holes.objects
            if hasattr(o, "x") and hasattr(o, "y")
        }
        for fx, fy in (
            (r, r),
            (layout.panel_width_mm - r, r),
            (r, layout.panel_height_mm - r),
            (layout.panel_width_mm - r, layout.panel_height_mm - r),
        ):
            assert (round(fx, 3), round(fy, 3)) in hole_pts

        # Совместимость с ExcellonToG-Code (отдельные парсеры отверстий и слотов)
        if EXCELLON_TO_GCODE.exists():
            if str(EXCELLON_TO_GCODE) not in sys.path:
                sys.path.insert(0, str(EXCELLON_TO_GCODE))
            from core.parser import (
                detect_coordinate_format,
                detect_zero_suppression,
                parse_excellon_file,
                parse_slot_file,
            )

            h_fmt = detect_coordinate_format(str(holes_path))
            h_zm = detect_zero_suppression(str(holes_path))
            parsed_holes = parse_excellon_file(str(holes_path), coord_format=h_fmt, zero_mode=h_zm)
            assert h_fmt == "Exp"
            assert sum(len(d["holes"]) for d in parsed_holes.values()) == expected_hole_count

            s_fmt = detect_coordinate_format(str(slots_path))
            s_zm = detect_zero_suppression(str(slots_path))
            parsed_slots = parse_slot_file(str(slots_path), coord_format=s_fmt, zero_mode=s_zm)
            assert s_fmt == "Exp"
            got_slots = [s for d in parsed_slots.values() for s in d["slots"]]
            assert len(got_slots) == expected_slot_count

            # Сверяем координаты слотов с эталонным расчётом transform_cell_drill
            _, exp_slots = model.collect_panel_drill(layout)
            exp_segs = {
                tuple(sorted(((round(s.x1_mm, 3), round(s.y1_mm, 3)), (round(s.x2_mm, 3), round(s.y2_mm, 3)))))
                for s in exp_slots
            }
            got_segs = {
                tuple(sorted(((round(p1[0], 3), round(p1[1], 3)), (round(p2[0], 3), round(p2[1], 3)))))
                for p1, p2 in got_slots
            }
            assert got_segs == exp_segs

        if ALIS_PC.exists():
            if str(ALIS_PC) not in sys.path:
                sys.path.insert(0, str(ALIS_PC))
            from alis.gerber import load_excellon, load_gerber
            from alis.project.layer_modes import modes_for, role_for

            expected_modes = {
                "multi_panel_copper_top.gbr": (False, False),
                "multi_panel_copper_bot.gbr": (True, False),
                "multi_panel_mask_top.gbr": (False, True),
                "multi_panel_mask_bot.gbr": (True, True),
            }
            for gbr in gbr_files:
                res = load_gerber(gbr)
                assert res.ok, res.diagnostics.errors
                assert res.function.source == "x2"
                role = role_for(res.function)
                modes = modes_for(role)
                assert modes is not None, f"{gbr.name}: role={role}"
                exp_mir, exp_neg = expected_modes[gbr.name]
                assert modes.mirrored is exp_mir, f"{gbr.name}: {modes}"
                assert modes.invert is exp_neg, f"{gbr.name}: {modes}"

                cands_h = load_excellon(holes_path, board_bbox=res.bbox)
                assert cands_h.unambiguous is True
                cand_h = cands_h.suggestion()
                assert cand_h is not None
                assert cand_h.fits_board is True
                assert len(cand_h.drill.holes) == expected_hole_count
                assert len(cand_h.drill.slots) == 0

                cands_s = load_excellon(slots_path, board_bbox=res.bbox)
                assert cands_s.unambiguous is True
                cand_s = cands_s.suggestion()
                assert cand_s is not None
                assert cand_s.fits_board is True
                assert len(cand_s.drill.holes) == 0
                assert len(cand_s.drill.slots) == expected_slot_count
