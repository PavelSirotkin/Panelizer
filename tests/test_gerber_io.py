"""Тесты загрузки, проверки, преобразований и экспорта Gerber."""

from __future__ import annotations

import math
import sys
import warnings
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
    DrillSlot,
    DrillSource,
    GerberLoadError,
    GerberSource,
    detect_file_kind,
    export_panel_gerber,
    load_excellon_source,
    load_gerber_source,
    mirror_object_x,
    transform_cell_drill,
    transform_cell_objects,
    write_fiducials_excellon,
    write_panel_excellon,
)
from panelizer.model import CellPlacement, CellState, PanelModel

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "samples"
ALIS_PC = Path(r"d:\My\Temp\Python\ALIS\PC")

ALL_SAMPLE_FILES = sorted(
    p for p in SAMPLES.rglob("*") if p.is_file() and detect_file_kind(p) == "gerber"
)
ALL_DRILL_FILES = sorted(
    p for p in SAMPLES.rglob("*") if p.is_file() and detect_file_kind(p) == "excellon"
)


def _write_gbr(tmp_path: Path, name: str, content: str, encoding: str = "utf-8") -> Path:
    path = tmp_path / name
    path.write_bytes(content.encode(encoding))
    return path


def _minimal_gerber(body: str, header: str = "%FSLAX46Y46*%\n%MOMM*%\n") -> str:
    return f"{header}{body}\nM02*\n"


class TestPrescanValidation:
    def test_missing_fs_rejected(self, tmp_path: Path) -> None:
        path = _write_gbr(tmp_path, "no_fs.gbr", "%MOMM*%\nM02*\n")
        with pytest.raises(GerberLoadError, match="%FS"):
            load_gerber_source(path)

    def test_unreadable_fs_rejected(self, tmp_path: Path) -> None:
        path = _write_gbr(tmp_path, "bad_fs.gbr", "%FSBAD*%\n%MOMM*%\nM02*\n")
        with pytest.raises(GerberLoadError, match="%FS") as exc_info:
            load_gerber_source(path)
        assert exc_info.value.line == 1

    def test_non_la_fs_rejected(self, tmp_path: Path) -> None:
        for code in ("TI", "TA", "LI"):
            path = _write_gbr(
                tmp_path,
                f"fs_{code}.gbr",
                f"%FS{code}X46Y46*%\n%MOMM*%\nM02*\n",
            )
            with pytest.raises(GerberLoadError, match="LA"):
                load_gerber_source(path)

    def test_excessive_precision_rejected(self, tmp_path: Path) -> None:
        path = _write_gbr(tmp_path, "fs_big.gbr", "%FSLAX56Y46*%\n%MOMM*%\nM02*\n")
        with pytest.raises(GerberLoadError, match=r"4\.6"):
            load_gerber_source(path)

    def test_missing_mo_rejected(self, tmp_path: Path) -> None:
        path = _write_gbr(tmp_path, "no_mo.gbr", "%FSLAX46Y46*%\nM02*\n")
        with pytest.raises(GerberLoadError, match="%MO"):
            load_gerber_source(path)

    def test_old_unit_g71_accepted_with_warning(self, tmp_path: Path) -> None:
        content = "%FSLAX46Y46*%\nG71*\n%ADD10C,0.5*%\nD10*\nX0Y0D02*\nX10000000Y0D01*\nM02*\n"
        path = _write_gbr(tmp_path, "g71.gbr", content)
        src = load_gerber_source(path)
        assert src.width_mm == pytest.approx(10.5, abs=1e-3)
        assert any("G71" in w for w in src.warnings)

    @pytest.mark.parametrize(
        ("cmd_line", "expected"),
        [
            ("G74*", "G74"),
            ("%SRX2Y2I10.0J10.0*%", "%SR"),
            ("%AB10*%", "%AB"),
            ("G91*", "G91"),
        ],
    )
    def test_forbidden_commands_rejected_with_line_number(
        self, tmp_path: Path, cmd_line: str, expected: str
    ) -> None:
        body = f"%ADD10C,0.5*%\n{cmd_line}\nD10*\nX0Y0D03*"
        path = _write_gbr(tmp_path, "bad.gbr", _minimal_gerber(body))
        with pytest.raises(GerberLoadError, match=expected) as exc_info:
            load_gerber_source(path)
        assert exc_info.value.line == 4

    def test_comments_and_x2_attrs_do_not_trigger_false_error(self, tmp_path: Path) -> None:
        body = (
            "G04 G74 %SRX2 %AB G91 comment*\n"
            "%TO.N,G74_NET*%\n"
            "%ADD10C,1.0*%\n"
            "D10*\nX0Y0D02*\nX5000000Y0D01*"
        )
        path = _write_gbr(tmp_path, "ok_comment.gbr", _minimal_gerber(body))
        src = load_gerber_source(path)
        assert src.width_mm == pytest.approx(6.0, abs=1e-3)

    def test_unclosed_region_rejected(self, tmp_path: Path) -> None:
        body = "G36*\nX0Y0D02*\nX1000000Y0D01*"
        path = _write_gbr(tmp_path, "unclosed.gbr", _minimal_gerber(body))
        with pytest.raises(GerberLoadError, match="G36") as exc_info:
            load_gerber_source(path)
        assert exc_info.value.line == 3

    def test_rs274d_rejected(self, tmp_path: Path) -> None:
        body = "D10*\nX0Y0D03*"
        path = _write_gbr(tmp_path, "rs274d.gbr", _minimal_gerber(body))
        with pytest.raises(GerberLoadError, match="RS-274D"):
            load_gerber_source(path)

    def test_undefined_aperture_rejected(self, tmp_path: Path) -> None:
        body = "%ADD10C,0.5*%\nD15*\nX0Y0D03*"
        path = _write_gbr(tmp_path, "undef.gbr", _minimal_gerber(body))
        with pytest.raises(GerberLoadError, match="D15") as exc_info:
            load_gerber_source(path)
        assert exc_info.value.line == 4

    def test_empty_geometry_rejected(self, tmp_path: Path) -> None:
        path = _write_gbr(tmp_path, "empty.gbr", _minimal_gerber("%ADD10C,0.5*%"))
        with pytest.raises(GerberLoadError, match="геометрии"):
            load_gerber_source(path)


class TestSamplesAndRoundTrip:
    @pytest.mark.parametrize("sample_path", ALL_SAMPLE_FILES, ids=lambda p: p.name)
    def test_all_cad_samples_load_and_normalize_to_origin(self, sample_path: Path) -> None:
        src = load_gerber_source(sample_path)
        assert src.width_mm > 0.0
        assert src.height_mm > 0.0
        bb = src.gerber.bounding_box(unit=MM)
        assert bb is not None
        assert bb[0][0] == pytest.approx(0.0, abs=1e-4)
        assert bb[0][1] == pytest.approx(0.0, abs=1e-4)

    def test_mixed_cad_panel_round_trip_and_alis_compatibility(self, tmp_path: Path) -> None:
        altium_macro = load_gerber_source(
            SAMPLES / "Altium" / "HLDI_G431RxT6_CH334R_EXT_Ldrw_Copper_Signal_Top.gbr"
        )
        diptrace_ru = load_gerber_source(SAMPLES / "DipTrace" / "1 - Верхний.gbr")
        kicad = load_gerber_source(SAMPLES / "KiCAD" / "555-F_Cu.gtl")
        sprint = load_gerber_source(SAMPLES / "SprintLayout" / "motor ir2101_copper_top.gbr")

        items = [
            (altium_macro, True, 1.5, True),
            (diptrace_ru, False, 0.0, True),
            (kicad, True, 0.0, False),
            (sprint, False, 0.0, False),
        ]
        placements: list[CellPlacement] = []
        cur_x = 0.0
        gap_x = 2.5
        max_h = 0.0
        for idx, (src, neg, margin, mir) in enumerate(items):
            cell = CellState(
                source=src,
                negative=neg,
                negative_margin_mm=margin,
                mirror_x=mir,
            )
            eff_w = cell.effective_width_mm
            eff_h = cell.effective_height_mm
            placements.append(
                CellPlacement(
                    row=0,
                    col=idx,
                    cell=cell,
                    cell_x_mm=cur_x,
                    cell_y_mm=0.0,
                    cell_w_mm=eff_w,
                    cell_h_mm=eff_h,
                    content_x_mm=cur_x,
                    content_y_mm=0.0,
                    content_w_mm=eff_w,
                    content_h_mm=eff_h,
                )
            )
            cur_x += eff_w + gap_x
            max_h = max(max_h, eff_h)

        expected_w = cur_x - gap_x
        out_path = tmp_path / "panel_mixed.gbr"
        export_panel_gerber(placements, out_path)

        text = out_path.read_text(encoding="utf-8")
        assert "%MOMM*%" in text
        assert "%FSLAX46Y46*%" in text
        assert "G75*" in text
        assert "\nG75\n" not in text
        assert "%SR" not in text
        assert "%AB" not in text

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            reloaded = GerberFile.open(str(out_path))
        g75_warns = [str(w.message) for w in caught if "G75" in str(w.message)]
        assert g75_warns == []

        bb = reloaded.bounding_box(unit=MM)
        assert bb is not None
        assert (bb[1][0] - bb[0][0]) == pytest.approx(expected_w, abs=0.01)
        assert (bb[1][1] - bb[0][1]) == pytest.approx(max_h, abs=0.01)

        if ALIS_PC.exists():
            if str(ALIS_PC) not in sys.path:
                sys.path.insert(0, str(ALIS_PC))
            from alis.gerber import load_gerber

            alis_res = load_gerber(out_path)
            assert alis_res.ok, alis_res.diagnostics.errors
            assert alis_res.bbox is not None
            alis_w = (alis_res.bbox.max_x - alis_res.bbox.min_x) / 1e6
            alis_h = (alis_res.bbox.max_y - alis_res.bbox.min_y) / 1e6
            # У SprintLayout крайняя правая линия имеет ширину 0.65 мм (полуширина 0.325 мм):
            # gerbonara включает толщину штриха в bbox, а ALIS на одиночном слое — нет.
            sprint_alis = load_gerber(sprint.path)
            assert sprint_alis.bbox is not None
            sprint_alis_w = (sprint_alis.bbox.max_x - sprint_alis.bbox.min_x) / 1e6
            last_delta = sprint.width_mm - sprint_alis_w
            assert alis_w == pytest.approx(expected_w - last_delta, abs=0.02)
            assert alis_h == pytest.approx(max_h, abs=0.02)


class TestTransforms:
    def test_mirror_line_x(self) -> None:
        line = go.Line(1.0, 2.0, 4.0, 6.0, ap.CircleAperture(0.5, unit=MM), unit=MM)
        out = mirror_object_x(line, width_mm=10.0)
        assert len(out) == 1
        m = out[0]
        assert isinstance(m, go.Line)
        assert m.x1 == pytest.approx(9.0)
        assert m.y1 == pytest.approx(2.0)
        assert m.x2 == pytest.approx(6.0)
        assert m.y2 == pytest.approx(6.0)

    def test_mirror_arc_flips_relative_cx_and_clockwise(self) -> None:
        # Центр абсолютный = (2+3, 1+0) = (5, 1), конец = (5, 4), CCW
        arc = go.Arc(
            x1=2.0,
            y1=1.0,
            x2=5.0,
            y2=4.0,
            cx=3.0,
            cy=0.0,
            clockwise=False,
            aperture=ap.CircleAperture(0.4, unit=MM),
            unit=MM,
        )
        out = mirror_object_x(arc, width_mm=10.0)
        assert len(out) == 1
        m = out[0]
        assert isinstance(m, go.Arc)
        assert m.x1 == pytest.approx(8.0)
        assert m.y1 == pytest.approx(1.0)
        assert m.x2 == pytest.approx(5.0)
        assert m.y2 == pytest.approx(4.0)
        assert m.cx == pytest.approx(-3.0)
        assert m.cy == pytest.approx(0.0)
        assert m.center[0] == pytest.approx(5.0)
        assert m.center[1] == pytest.approx(1.0)
        assert m.clockwise is True

    def test_mirror_region_with_arc(self) -> None:
        reg = go.Region(
            outline=[(1.0, 0.0), (5.0, 0.0), (3.0, 2.0)],
            arc_centers=[(False, (3.0, 0.0)), None, None],
            polarity_dark=True,
            unit=MM,
        )
        out = mirror_object_x(reg, width_mm=10.0)
        assert len(out) == 1
        m = out[0]
        assert isinstance(m, go.Region)
        assert m.outline[:3] == pytest.approx([(9.0, 0.0), (5.0, 0.0), (7.0, 2.0)])
        assert m.arc_centers[0] is not None
        cw, (cx, cy) = m.arc_centers[0]
        assert cw is True
        assert cx == pytest.approx(7.0)
        assert cy == pytest.approx(0.0)
        assert m.arc_centers[1] is None

    def test_mirror_polygon_flash_rotation(self) -> None:
        rot = 0.4
        poly = ap.PolygonAperture(diameter=2.0, n_vertices=5, rotation=rot, unit=MM)
        flash = go.Flash(x=2.0, y=3.0, aperture=poly, polarity_dark=True, unit=MM)
        out = mirror_object_x(flash, width_mm=10.0)
        assert len(out) == 1
        m = out[0]
        assert isinstance(m, go.Flash)
        assert m.x == pytest.approx(8.0)
        assert m.y == pytest.approx(3.0)
        assert m.aperture.rotation == pytest.approx((math.pi - rot) % (2.0 * math.pi))

    def test_mirror_macro_flash_expands_and_mirrors(self) -> None:
        src = load_gerber_source(
            SAMPLES / "Altium" / "HLDI_G431RxT6_CH334R_EXT_Ldrw_Copper_Signal_Top.gbr"
        )
        macro_flashes = [
            obj
            for obj in src.gerber.objects
            if isinstance(obj, go.Flash) and isinstance(obj.aperture, ap.ApertureMacroInstance)
        ]
        assert macro_flashes
        flash = macro_flashes[0]
        out = mirror_object_x(flash, width_mm=src.width_mm)
        assert len(out) > 0
        gf_orig = GerberFile(objects=[flash], import_settings=None)
        gf_mir = GerberFile(objects=out, import_settings=None)
        bb1 = gf_orig.bounding_box(unit=MM)
        bb2 = gf_mir.bounding_box(unit=MM)
        assert bb1 is not None and bb2 is not None
        assert bb2[0][0] == pytest.approx(src.width_mm - bb1[1][0], abs=1e-3)
        assert bb2[1][0] == pytest.approx(src.width_mm - bb1[0][0], abs=1e-3)

    def test_negative_adds_dark_background_with_margin_and_inverts_polarity(self) -> None:
        dark_line = go.Line(1.0, 2.0, 5.0, 2.0, ap.CircleAperture(1.0, unit=MM), polarity_dark=True, unit=MM)
        clear_line = go.Line(2.0, 3.0, 4.0, 3.0, ap.CircleAperture(0.5, unit=MM), polarity_dark=False, unit=MM)
        gf = GerberFile(objects=[dark_line, clear_line], import_settings=None)
        src = GerberSource(
            path=Path("mem.gbr"),
            name="mem.gbr",
            gerber=gf,
            width_mm=10.0,
            height_mm=6.0,
        )
        out = transform_cell_objects(
            src,
            mirror_x=True,
            negative=True,
            negative_margin_mm=2.0,
            offset_x_mm=100.0,
            offset_y_mm=50.0,
        )
        assert len(out) == 3
        bg = out[0]
        assert isinstance(bg, go.Region)
        assert bg.polarity_dark is True
        bg_bb = bg.bounding_box(unit=MM)
        assert bg_bb[0] == pytest.approx((100.0, 50.0))
        assert bg_bb[1] == pytest.approx((114.0, 60.0))

        # dark_line -> зеркало (x: 1->9, 5->5) -> отступ +2 (11, 7) -> смещение +100 (111, 107) и инверсия polar
        m_dark = out[1]
        assert m_dark.polarity_dark is False
        assert m_dark.x1 == pytest.approx(111.0)
        assert m_dark.x2 == pytest.approx(107.0)
        assert m_dark.y1 == pytest.approx(54.0)

        # clear_line -> становится dark
        m_clear = out[2]
        assert m_clear.polarity_dark is True

    def test_negative_margin_cannot_be_negative(self) -> None:
        src = GerberSource(
            path=Path("mem.gbr"),
            name="mem.gbr",
            gerber=GerberFile(objects=[], import_settings=None),
            width_mm=10.0,
            height_mm=10.0,
        )
        with pytest.raises(ValueError, match="отступ"):
            transform_cell_objects(
                src,
                mirror_x=False,
                negative=True,
                negative_margin_mm=-0.5,
                offset_x_mm=0.0,
                offset_y_mm=0.0,
            )


class TestFiducialsExport:
    def test_write_fiducials_excellon_readable_by_gerbonara(self, tmp_path: Path) -> None:
        pts = [(0.25, 0.25), (49.75, 0.25), (0.25, 29.75), (49.75, 29.75)]
        drl_path = tmp_path / "fids.drl"
        write_fiducials_excellon(pts, drl_path)
        assert drl_path.exists()

        ex = ExcellonFile.open(str(drl_path))
        assert len(ex.objects) == 4
        coords = sorted((round(float(o.x), 4), round(float(o.y), 4)) for o in ex.objects)
        assert coords == sorted(pts)
        for obj in ex.objects:
            assert float(obj.tool.diameter) == pytest.approx(FIDUCIAL_DIAMETER_MM, abs=1e-4)

    def test_panel_with_fiducials_round_trip_and_alis_excellon(self, tmp_path: Path) -> None:
        model = PanelModel(rows=1, cols=2, gap_x_mm=2.0, gap_y_mm=2.0)
        model.set_auto_fiducials(True)
        src = load_gerber_source(SAMPLES / "DipTrace" / "1 - Верхний.gbr")
        model.cells[(0, 0)] = CellState(source=src)
        model.cells[(0, 1)] = CellState(source=src)

        layout = model.compute_export_layout()
        expected_w = 2.0 * src.width_mm + 2.0 + 2.0 * FIDUCIAL_MARGIN_MM
        expected_h = src.height_mm + 2.0 * FIDUCIAL_MARGIN_MM
        assert layout.panel_width_mm == pytest.approx(expected_w, abs=1e-4)
        assert layout.panel_height_mm == pytest.approx(expected_h, abs=1e-4)

        gbr_only_path = tmp_path / "panel_fid_only.gbr"
        model.export_gerber(gbr_only_path)
        assert gbr_only_path.exists()
        assert not gbr_only_path.with_suffix(".drl").exists()

        model.set_export_drill(True)
        gbr_path = tmp_path / "panel_fid.gbr"
        drl_path = tmp_path / "panel_fid.drl"
        model.export_gerber(gbr_path)
        assert gbr_path.exists()
        assert drl_path.exists()

        gf = GerberFile.open(str(gbr_path))
        bb = gf.bounding_box(unit=MM)
        assert bb is not None
        assert bb[0][0] == pytest.approx(0.0, abs=0.01)
        assert bb[0][1] == pytest.approx(0.0, abs=0.01)
        assert bb[1][0] == pytest.approx(expected_w, abs=0.01)
        assert bb[1][1] == pytest.approx(expected_h, abs=0.01)

        if ALIS_PC.exists():
            if str(ALIS_PC) not in sys.path:
                sys.path.insert(0, str(ALIS_PC))
            from alis.gerber import load_excellon, load_gerber

            alis_gbr = load_gerber(gbr_path)
            assert alis_gbr.ok, alis_gbr.diagnostics.errors
            candidates = load_excellon(drl_path, board_bbox=alis_gbr.bbox)
            assert candidates.unambiguous is True
            cand = candidates.suggestion()
            assert cand is not None
            assert cand.fits_board is True
            assert len(cand.drill) == 4
            got_pts = sorted((h.center[0] / 1e6, h.center[1] / 1e6) for h in cand.drill.holes)
            exp_pts = sorted(layout.fiducials)
            for (gx, gy), (ex_x, ex_y) in zip(got_pts, exp_pts, strict=True):
                assert gx == pytest.approx(ex_x, abs=0.005)
                assert gy == pytest.approx(ex_y, abs=0.005)
            for h in cand.drill.holes:
                assert h.diameter / 1e6 == pytest.approx(FIDUCIAL_DIAMETER_MM, abs=0.005)


class TestExcellonSupport:
    def test_detect_file_kind_for_all_samples(self) -> None:
        assert len(ALL_SAMPLE_FILES) == 7
        assert len(ALL_DRILL_FILES) == 4
        for p in ALL_DRILL_FILES:
            assert detect_file_kind(p) == "excellon"
        for p in ALL_SAMPLE_FILES:
            assert detect_file_kind(p) == "gerber"

    def test_detect_file_kind_by_extension_fallback(self) -> None:
        assert detect_file_kind("holes.drl", text="") == "excellon"
        assert detect_file_kind("holes.TXT", text="") == "excellon"
        assert detect_file_kind("layer.gbr", text="") == "gerber"
        # Содержимое важнее расширения: Gerber в файле .txt — это gerber
        assert detect_file_kind("layer.txt", text="%FSLAX46Y46*%\n%MOMM*%\nM02*\n") == "gerber"

    @pytest.mark.parametrize("drill_path", ALL_DRILL_FILES, ids=lambda p: p.name)
    def test_all_cad_drill_samples_load(self, drill_path: Path) -> None:
        drill = load_excellon_source(drill_path)
        assert drill.total_count > 0
        assert drill.width_mm > 0.0
        assert drill.height_mm > 0.0

    def test_kicad_declared_format_and_empty_error(self, tmp_path: Path) -> None:
        kicad_drl = tmp_path / "kicad.drl"
        kicad_drl.write_text(
            "M48\n"
            "; FORMAT={3:3/ absolute / metric / suppress leading zeros}\n"
            "METRIC,TZ\n"
            "T1C0.8\n"
            "%\n"
            "T1\n"
            "X12500Y25000\n"
            "M30\n",
            encoding="utf-8",
        )
        drill = load_excellon_source(kicad_drl)
        assert len(drill.holes) == 1
        assert drill.holes[0].x_mm == pytest.approx(12.5, abs=1e-4)
        assert drill.holes[0].y_mm == pytest.approx(25.0, abs=1e-4)
        assert drill.holes[0].diameter_mm == pytest.approx(0.8, abs=1e-4)

        empty_drl = tmp_path / "empty.drl"
        empty_drl.write_text("M48\nMETRIC,TZ\nT01C0.5\n%\nM30\n", encoding="utf-8")
        with pytest.raises(GerberLoadError, match="отверстий"):
            load_excellon_source(empty_drl)

    def test_transform_cell_drill_mirror_negative_offset(self) -> None:
        drill = DrillSource(
            path=Path("d.drl"),
            name="d.drl",
            holes=(DrillHole(x_mm=12.0, y_mm=23.0, diameter_mm=0.8),),
            slots=(DrillSlot(x1_mm=11.0, y1_mm=22.0, x2_mm=14.0, y2_mm=22.0, diameter_mm=1.0),),
            origin_x_mm=10.0,
            origin_y_mm=20.0,
            width_mm=5.0,
            height_mm=5.0,
        )
        holes, slots = transform_cell_drill(
            drill,
            ref_origin_x_mm=10.0,
            ref_origin_y_mm=20.0,
            ref_width_mm=20.0,
            mirror_x=True,
            negative=True,
            negative_margin_mm=1.5,
            offset_x_mm=100.0,
            offset_y_mm=50.0,
        )
        # hole: rel=(2,3) -> mirror=(18,3) -> margin=(19.5,4.5) -> offset=(119.5,54.5)
        assert holes[0].x_mm == pytest.approx(119.5)
        assert holes[0].y_mm == pytest.approx(54.5)
        assert holes[0].diameter_mm == pytest.approx(0.8)
        # slot: rel=(1,2)-(4,2) -> mirror=(19,2)-(16,2) -> margin+offset=(120.5,53.5)-(117.5,53.5)
        assert slots[0].x1_mm == pytest.approx(120.5)
        assert slots[0].y1_mm == pytest.approx(53.5)
        assert slots[0].x2_mm == pytest.approx(117.5)
        assert slots[0].y2_mm == pytest.approx(53.5)
        assert slots[0].diameter_mm == pytest.approx(1.0)

        with pytest.raises(ValueError, match="отступ"):
            transform_cell_drill(
                drill,
                ref_origin_x_mm=0.0,
                ref_origin_y_mm=0.0,
                ref_width_mm=10.0,
                mirror_x=False,
                negative=True,
                negative_margin_mm=-1.0,
                offset_x_mm=0.0,
                offset_y_mm=0.0,
            )

    def test_write_panel_excellon_groups_tools_and_slots(self, tmp_path: Path) -> None:
        out = tmp_path / "merged.drl"
        write_panel_excellon(
            holes=[
                DrillHole(1.0, 2.0, 0.8),
                DrillHole(3.0, 4.0, 0.5),
                DrillHole(5.0, 6.0, 0.8),
            ],
            slots=[DrillSlot(10.0, 10.0, 14.0, 10.0, 1.0)],
            output_path=out,
        )
        ex = ExcellonFile.open(str(out))
        assert len(ex.objects) == 4
        text = out.read_text(encoding="utf-8")
        assert "T01C0.500" in text
        assert "T02C0.800" in text
        assert "T03C1.000" in text
        assert "G85" in text

    def test_full_panel_gerber_and_excellon_alis_round_trip(self, tmp_path: Path) -> None:
        model = PanelModel(rows=1, cols=2, gap_x_mm=2.0, gap_y_mm=2.0)
        model.set_auto_fiducials(True)
        model.set_export_drill(True)

        board_gbr = SAMPLES / "Altium" / "Board_Copper_Signal_Top.gbr"
        board_drl = SAMPLES / "Altium" / "Board-RoundHoles.TXT"
        hldi_gbr = SAMPLES / "Altium" / "HLDI_G431RxT6_CH334R_EXT_Ldrw_Copper_Signal_Top.gbr"
        hldi_slots = SAMPLES / "Altium" / "HLDI_G431RxT6_CH334R_EXT_Ldrw-SlotHoles.TXT"

        model.set_selected(0, 0, True)
        model.load_files_to_selected([board_drl, board_gbr])  # намеренно Excellon первым
        model.apply_transforms_to_selected(negative=True, negative_margin_mm=1.0, mirror_x=True)
        model.clear_selection()

        model.set_selected(0, 1, True)
        model.load_files_to_selected([hldi_gbr, hldi_slots])
        model.clear_selection()

        gbr_out = tmp_path / "full_panel.gbr"
        drl_out = tmp_path / "full_panel.drl"
        model.export_gerber(gbr_out)
        assert gbr_out.exists()
        assert drl_out.exists()

        layout = model.compute_export_layout()
        gf = GerberFile.open(str(gbr_out))
        gbb = gf.bounding_box(unit=MM)
        assert gbb is not None
        assert (gbb[1][0] - gbb[0][0]) == pytest.approx(layout.panel_width_mm, abs=0.01)
        assert (gbb[1][1] - gbb[0][1]) == pytest.approx(layout.panel_height_mm, abs=0.01)

        if ALIS_PC.exists():
            if str(ALIS_PC) not in sys.path:
                sys.path.insert(0, str(ALIS_PC))
            from alis.gerber import load_excellon, load_gerber

            alis_gbr = load_gerber(gbr_out)
            assert alis_gbr.ok, alis_gbr.diagnostics.errors
            cands = load_excellon(drl_out, board_bbox=alis_gbr.bbox)
            assert cands.unambiguous is True
            cand = cands.suggestion()
            assert cand is not None
            assert cand.fits_board is True
            # 136 отв. платы + 4 репера = 140 отв., плюс 3 паза G85
            assert len(cand.drill.holes) == 136 + 4
            assert len(cand.drill.slots) == 3
