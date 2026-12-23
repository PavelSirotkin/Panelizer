"""Тесты загрузки, проверки, преобразований и экспорта Gerber / Excellon."""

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
    export_panel_profile_gerber,
    load_excellon_source,
    load_gerber_source,
    merge_drill_sources,
    mirror_object_x,
    rotate_object_cw,
    transform_cell_drill,
    transform_cell_objects,
    write_fiducials_excellon,
    write_panel_excellon,
    write_panel_slots_excellon,
)
from panelizer.layers import LayerId
from panelizer.model import CellPlacement, CellState, PanelModel

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "samples"
ALIS_PC = Path(r"d:\My\Temp\Python\ALIS\PC")

ALL_SAMPLE_FILES = sorted(
    p
    for p in SAMPLES.rglob("*")
    if p.is_file() and p.parent.name != "Multi" and detect_file_kind(p) == "gerber"
)
ALL_DRILL_FILES = sorted(
    p
    for p in SAMPLES.rglob("*")
    if p.is_file() and p.parent.name != "Multi" and detect_file_kind(p) == "excellon"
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

    def test_mixed_cad_panel_round_trip_and_x2_header(self, tmp_path: Path) -> None:
        altium_macro = load_gerber_source(
            SAMPLES / "Altium" / "HLDI_G431RxT6_CH334R_EXT_Ldrw_Copper_Signal_Top.gbr"
        )
        diptrace_ru = load_gerber_source(SAMPLES / "DipTrace" / "1 - Верхний.gbr")
        kicad = load_gerber_source(SAMPLES / "KiCAD" / "555-F_Cu.gtl")
        sprint = load_gerber_source(SAMPLES / "SprintLayout" / "motor ir2101_copper_top.gbr")

        placements: list[CellPlacement] = []
        cur_x = 0.0
        gap_x = 2.5
        max_h = 0.0
        for idx, src in enumerate((altium_macro, diptrace_ru, kicad, sprint)):
            cell = CellState(layers={LayerId.COPPER_TOP: src})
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
        export_panel_gerber(
            placements,
            out_path,
            layer_id=LayerId.COPPER_TOP,
            negative=False,
            mirror_x=False,
            panel_width_mm=expected_w,
        )

        text = out_path.read_text(encoding="utf-8")
        assert "%TF.FileFunction,Copper,L1,Top,Signal*%" in text
        assert "%TF.FilePolarity,Positive*%" in text

        neg_path = tmp_path / "panel_neg.gbr"
        export_panel_gerber(
            placements[:1],
            neg_path,
            layer_id=LayerId.MASK_TOP,
            negative=True,
            mirror_x=False,
            panel_width_mm=placements[0].cell_w_mm,
        )
        neg_text = neg_path.read_text(encoding="utf-8")
        assert "%TF.FileFunction,Soldermask,Top*%" in neg_text
        assert "%TF.FilePolarity,Negative*%" in neg_text
        assert "%MOMM*%" in text
        assert "%FSLAX46Y46*%" in text
        assert "G75*" in text
        assert "\nG75\n" not in text
        assert "%SR" not in text
        assert "%AB" not in text

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            reloaded = GerberFile.open(str(out_path))
        assert [str(w.message) for w in caught if "G75" in str(w.message)] == []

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
            assert alis_res.function.source == "x2"
            assert alis_res.function.kind == "copper"
            assert alis_res.function.side == "top"
            assert alis_res.bbox is not None
            alis_w = (alis_res.bbox.max_x - alis_res.bbox.min_x) / 1e6
            alis_h = (alis_res.bbox.max_y - alis_res.bbox.min_y) / 1e6
            sprint_alis = load_gerber(sprint.path)
            assert sprint_alis.bbox is not None
            last_delta = sprint.width_mm - (
                (sprint_alis.bbox.max_x - sprint_alis.bbox.min_x) / 1e6
            )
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
        assert m.x2 == pytest.approx(5.0)
        assert m.cx == pytest.approx(-3.0)
        assert m.center[0] == pytest.approx(5.0)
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

    def test_mirror_polygon_flash_rotation(self) -> None:
        rot = 0.4
        poly = ap.PolygonAperture(diameter=2.0, n_vertices=5, rotation=rot, unit=MM)
        flash = go.Flash(x=2.0, y=3.0, aperture=poly, polarity_dark=True, unit=MM)
        out = mirror_object_x(flash, width_mm=10.0)
        assert len(out) == 1
        m = out[0]
        assert isinstance(m, go.Flash)
        assert m.x == pytest.approx(8.0)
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
        bb1 = GerberFile(objects=[flash], import_settings=None).bounding_box(unit=MM)
        bb2 = GerberFile(objects=out, import_settings=None).bounding_box(unit=MM)
        assert bb1 is not None and bb2 is not None
        assert bb2[0][0] == pytest.approx(src.width_mm - bb1[1][0], abs=1e-3)
        assert bb2[1][0] == pytest.approx(src.width_mm - bb1[0][0], abs=1e-3)

    def test_negative_uses_unified_ref_box_with_zero_margin(self) -> None:
        dark_line = go.Line(1.0, 2.0, 5.0, 2.0, ap.CircleAperture(1.0, unit=MM), polarity_dark=True, unit=MM)
        clear_line = go.Line(2.0, 3.0, 4.0, 3.0, ap.CircleAperture(0.5, unit=MM), polarity_dark=False, unit=MM)
        src = GerberSource(
            path=Path("mem.gbr"),
            name="mem.gbr",
            gerber=GerberFile(objects=[dark_line, clear_line], import_settings=None),
            width_mm=10.0,
            height_mm=6.0,
            origin_x_mm=12.0,
            origin_y_mm=24.0,
        )
        # Единая рамка шире и выше самого слоя: (10, 20) .. (30, 36) -> 20 x 16
        out = transform_cell_objects(
            src,
            ref_origin_x_mm=10.0,
            ref_origin_y_mm=20.0,
            ref_width_mm=20.0,
            ref_height_mm=16.0,
            negative=True,
            offset_x_mm=100.0,
            offset_y_mm=50.0,
        )
        assert len(out) == 3
        bg = out[0]
        assert isinstance(bg, go.Region)
        assert bg.polarity_dark is True
        bg_bb = bg.bounding_box(unit=MM)
        assert bg_bb[0] == pytest.approx((100.0, 50.0))
        assert bg_bb[1] == pytest.approx((120.0, 66.0))

        # dark_line: shift=(+2,+4) -> (3,6)-(7,6) -> offset=(103,56)-(107,56), polarity flipped
        m_dark = out[1]
        assert m_dark.polarity_dark is False
        assert m_dark.x1 == pytest.approx(103.0)
        assert m_dark.x2 == pytest.approx(107.0)
        assert m_dark.y1 == pytest.approx(56.0)
        assert out[2].polarity_dark is True

    def test_rotate_line_arc_region_and_apertures_cw(self) -> None:
        line = go.Line(1.0, 2.0, 4.0, 6.0, ap.RectangleAperture(2.0, 0.5, unit=MM), unit=MM)
        r90 = rotate_object_cw(line, width_mm=10.0, height_mm=8.0, angle_deg=90)[0]
        assert isinstance(r90, go.Line)
        assert (r90.x1, r90.y1) == pytest.approx((2.0, 9.0))
        assert (r90.x2, r90.y2) == pytest.approx((6.0, 6.0))
        assert isinstance(r90.aperture, ap.RectangleAperture)
        assert (r90.aperture.w, r90.aperture.h) == pytest.approx((0.5, 2.0))

        # 4 последовательных поворота на 90° возвращают объект в исходное положение
        cur: list[go.GerberObject] = [line]
        w, h = 10.0, 8.0
        for _ in range(4):
            cur = rotate_object_cw(cur[0], width_mm=w, height_mm=h, angle_deg=90)
            w, h = h, w
        back = cur[0]
        assert (back.x1, back.y1, back.x2, back.y2) == pytest.approx((1.0, 2.0, 4.0, 6.0))
        assert (back.aperture.w, back.aperture.h) == pytest.approx((2.0, 0.5))

        arc = go.Arc(
            x1=2.0, y1=1.0, x2=5.0, y2=4.0, cx=3.0, cy=0.0, clockwise=False,
            aperture=ap.ObroundAperture(1.2, 0.6, unit=MM), unit=MM,
        )
        a90 = rotate_object_cw(arc, width_mm=10.0, height_mm=8.0, angle_deg=90)[0]
        assert isinstance(a90, go.Arc)
        assert (a90.x1, a90.y1) == pytest.approx((1.0, 8.0))
        assert (a90.x2, a90.y2) == pytest.approx((4.0, 5.0))
        assert (a90.cx, a90.cy) == pytest.approx((0.0, -3.0))
        assert a90.clockwise is False
        assert (a90.aperture.w, a90.aperture.h) == pytest.approx((0.6, 1.2))

        reg = go.Region(
            outline=[(1.0, 0.0), (5.0, 0.0), (3.0, 2.0)],
            arc_centers=[(False, (3.0, 0.0)), None, (None, (None, None))],
            polarity_dark=True,
            unit=MM,
        )
        reg180 = rotate_object_cw(reg, width_mm=10.0, height_mm=8.0, angle_deg=180)[0]
        assert isinstance(reg180, go.Region)
        assert reg180.outline[:3] == pytest.approx([(9.0, 8.0), (5.0, 8.0), (7.0, 6.0)])
        assert reg180.arc_centers[0] is not None
        assert reg180.arc_centers[0][0] is False
        assert reg180.arc_centers[0][1] == pytest.approx((7.0, 8.0))
        assert reg180.arc_centers[1] is None

        poly = ap.PolygonAperture(diameter=2.0, n_vertices=5, rotation=0.4, unit=MM)
        p_flash = go.Flash(x=2.0, y=3.0, aperture=poly, polarity_dark=True, unit=MM)
        p270 = rotate_object_cw(p_flash, width_mm=10.0, height_mm=8.0, angle_deg=270)[0]
        assert (p270.x, p270.y) == pytest.approx((5.0, 2.0))
        assert p270.aperture.rotation == pytest.approx(
            (0.4 - math.radians(270)) % (2.0 * math.pi)
        )

    def test_rotate_macro_flash_swaps_bbox(self) -> None:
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
        out = rotate_object_cw(flash, width_mm=src.width_mm, height_mm=src.height_mm, angle_deg=90)
        bb1 = GerberFile(objects=[flash], import_settings=None).bounding_box(unit=MM)
        bb2 = GerberFile(objects=out, import_settings=None).bounding_box(unit=MM)
        assert bb1 is not None and bb2 is not None
        assert (bb2[1][0] - bb2[0][0]) == pytest.approx(bb1[1][1] - bb1[0][1], abs=1e-3)
        assert (bb2[1][1] - bb2[0][1]) == pytest.approx(bb1[1][0] - bb1[0][0], abs=1e-3)

    def test_rotate_invalid_angle_rejected(self) -> None:
        line = go.Line(0.0, 0.0, 1.0, 1.0, ap.CircleAperture(0.2, unit=MM), unit=MM)
        with pytest.raises(ValueError, match="90"):
            rotate_object_cw(line, width_mm=1.0, height_mm=1.0, angle_deg=45)


class TestFiducialsAndExcellon:
    def test_detect_file_kind_for_all_samples(self) -> None:
        assert len(ALL_SAMPLE_FILES) == 7
        assert len(ALL_DRILL_FILES) == 4
        for p in ALL_DRILL_FILES:
            assert detect_file_kind(p) == "excellon"
        for p in ALL_SAMPLE_FILES:
            assert detect_file_kind(p) == "gerber"
        assert detect_file_kind("holes.drl", text="") == "excellon"
        assert detect_file_kind("layer.txt", text="%FSLAX46Y46*%\n%MOMM*%\nM02*\n") == "gerber"

    @pytest.mark.parametrize("drill_path", ALL_DRILL_FILES, ids=lambda p: p.name)
    def test_all_cad_drill_samples_load(self, drill_path: Path) -> None:
        drill = load_excellon_source(drill_path)
        assert drill.total_count > 0

    def test_merge_drill_sources_combines_round_and_slots(self) -> None:
        r_src = load_excellon_source(
            SAMPLES / "Altium" / "HLDI_G431RxT6_CH334R_EXT_Ldrw-RoundHoles.TXT"
        )
        s_src = load_excellon_source(
            SAMPLES / "Altium" / "HLDI_G431RxT6_CH334R_EXT_Ldrw-SlotHoles.TXT"
        )
        merged = merge_drill_sources([r_src, s_src])
        assert len(merged.holes) == len(r_src.holes)
        assert len(merged.slots) == len(s_src.slots)
        assert "+" in merged.name
        assert merged.origin_x_mm <= r_src.origin_x_mm
        assert merged.origin_x_mm <= s_src.origin_x_mm

    def test_kicad_declared_format_and_empty_error(self, tmp_path: Path) -> None:
        kicad_drl = tmp_path / "kicad.drl"
        kicad_drl.write_text(
            "M48\n"
            "; FORMAT={3:3/ absolute / metric / suppress leading zeros}\n"
            "METRIC,TZ\n"
            "T1C0.8\n%\nT1\nX12500Y25000\nM30\n",
            encoding="utf-8",
        )
        drill = load_excellon_source(kicad_drl)
        assert drill.holes[0].x_mm == pytest.approx(12.5, abs=1e-4)
        assert drill.holes[0].y_mm == pytest.approx(25.0, abs=1e-4)

        empty_drl = tmp_path / "empty.drl"
        empty_drl.write_text("M48\nMETRIC,TZ\nT01C0.5\n%\nM30\n", encoding="utf-8")
        with pytest.raises(GerberLoadError, match="отверстий"):
            load_excellon_source(empty_drl)

    def test_transform_cell_drill_top_view(self) -> None:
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
            ref_width_mm=5.0,
            ref_height_mm=5.0,
            rotation_deg=0,
            offset_x_mm=100.0,
            offset_y_mm=50.0,
        )
        assert holes[0].x_mm == pytest.approx(102.0)
        assert holes[0].y_mm == pytest.approx(53.0)
        assert slots[0].x1_mm == pytest.approx(101.0)
        assert slots[0].x2_mm == pytest.approx(104.0)

        h90, s90 = transform_cell_drill(
            drill,
            ref_origin_x_mm=10.0,
            ref_origin_y_mm=20.0,
            ref_width_mm=5.0,
            ref_height_mm=6.0,
            rotation_deg=90,
            offset_x_mm=100.0,
            offset_y_mm=50.0,
        )
        # local hole (2, 3) -> 90 CW: (3, 5-2) = (3, 3) -> +(100, 50)
        assert (h90[0].x_mm, h90[0].y_mm) == pytest.approx((103.0, 53.0))
        # local slot (1, 2)-(4, 2) -> (2, 4)-(2, 1) -> +(100, 50)
        assert (s90[0].x1_mm, s90[0].y1_mm) == pytest.approx((102.0, 54.0))
        assert (s90[0].x2_mm, s90[0].y2_mm) == pytest.approx((102.0, 51.0))

    def test_write_fiducials_and_separate_excellon_files(self, tmp_path: Path) -> None:
        pts = [(0.25, 0.25), (49.75, 0.25), (0.25, 29.75), (49.75, 29.75)]
        drl_path = tmp_path / "fids.drl"
        write_fiducials_excellon(pts, drl_path)
        ex = ExcellonFile.open(str(drl_path))
        assert len(ex.objects) == 4
        for obj in ex.objects:
            assert float(obj.tool.diameter) == pytest.approx(FIDUCIAL_DIAMETER_MM, abs=1e-4)

        holes_drl = tmp_path / "holes.drl"
        write_panel_excellon(
            [DrillHole(1.0, 2.0, 0.8), DrillHole(3.0, 4.0, 0.5)],
            holes_drl,
        )
        holes_text = holes_drl.read_text(encoding="utf-8")
        assert "T01C0.500" in holes_text
        assert "T02C0.800" in holes_text
        assert "G85" not in holes_text

        slots_drl = tmp_path / "slots.drl"
        write_panel_slots_excellon(
            [DrillSlot(10.0, 10.0, 14.0, 10.0, 1.0)],
            slots_drl,
        )
        slots_text = slots_drl.read_text(encoding="utf-8")
        assert "T01C1.000" in slots_text
        assert "G00X10.0000Y10.0000" in slots_text
        assert "M15" in slots_text
        assert "G01X14.0000Y10.0000" in slots_text
        assert "M16" in slots_text
        assert "M17" in slots_text
        assert "G85" not in slots_text
        ex_slots = ExcellonFile.open(str(slots_drl))
        assert len(ex_slots.objects) == 1
        assert isinstance(ex_slots.objects[0], go.Line)

    def test_panel_fiducials_and_drill_gate(self, tmp_path: Path) -> None:
        model = PanelModel(rows=1, cols=2, gap_x_mm=2.0, gap_y_mm=2.0)
        model.set_auto_fiducials(True)
        src = load_gerber_source(SAMPLES / "DipTrace" / "1 - Верхний.gbr")
        model.cells[(0, 0)] = CellState(layers={LayerId.COPPER_TOP: src})
        model.cells[(0, 1)] = CellState(layers={LayerId.COPPER_TOP: src})

        # Без export_drill — .drl не создаётся
        written_no_drl = model.export_bundle(tmp_path / "no_drl")
        assert len(written_no_drl) == 1
        assert written_no_drl[0].name == "no_drl_copper_top.gbr"
        assert not (tmp_path / "no_drl.drl").exists()

        # С export_drill — создаётся и один .drl с 4 автореперами
        model.set_export_drill(True)
        written = model.export_bundle(tmp_path / "with_drl")
        assert len(written) == 2
        expected_w = 2.0 * src.width_mm + 2.0 + 2.0 * FIDUCIAL_MARGIN_MM
        expected_h = src.height_mm + 2.0 * FIDUCIAL_MARGIN_MM
        bb = GerberFile.open(str(tmp_path / "with_drl_copper_top.gbr")).bounding_box(unit=MM)
        assert bb is not None
        assert bb[1][0] - bb[0][0] == pytest.approx(expected_w, abs=0.01)
        assert bb[1][1] - bb[0][1] == pytest.approx(expected_h, abs=0.01)
        ex = ExcellonFile.open(str(tmp_path / "with_drl.drl"))
        assert len(ex.objects) == 4

    def test_export_panel_profile_gerber_has_no_fiducials(self, tmp_path: Path) -> None:
        model = PanelModel(rows=1, cols=2, gap_x_mm=2.0, gap_y_mm=2.0)
        model.set_auto_fiducials(True)
        model.set_export_profile(True)
        src = load_gerber_source(SAMPLES / "DipTrace" / "1 - Верхний.gbr")
        model.cells[(0, 0)] = CellState(layers={LayerId.COPPER_TOP: src})
        layout = model.compute_export_layout()
        out = tmp_path / "rect_profile.gbr"
        export_panel_profile_gerber(layout.placements, output_path=out)
        text = out.read_text(encoding="utf-8")
        assert "%TF.FileFunction,Profile,NP*%" in text
        assert "%TF.FilePolarity,Positive*%" in text
        assert "D03*" not in text
        reloaded = GerberFile.open(str(out))
        assert len(reloaded.objects) == 4
