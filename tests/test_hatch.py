"""Тесты сведения штрихованных Gerber-заливок в регионы G36/G37 (panelizer.hatch)."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from gerbonara import GerberFile
from gerbonara import apertures as ap
from gerbonara import graphic_objects as go
from gerbonara.utils import MM
from PySide6.QtGui import QImage
from shapely.geometry import LineString
from shapely.geometry import Polygon as ShapelyPolygon

import panelizer.gerber_io as gerber_io
from panelizer.gerber_io import (
    export_panel_gerber,
    load_gerber_source,
)
from panelizer.hatch import (
    HATCH_MIN_RUN,
    SIMPLIFY_TOLERANCE_MM,
    _pick_outer_occurrence,
    normalize_gerber_objects,
    polygon_to_keyhole_outline,
)
from panelizer.layers import LayerId
from panelizer.model import PanelModel
from panelizer.render import COPPER_COLOR, SUBSTRATE_COLOR, CellRenderer

ROOT = Path(__file__).resolve().parent.parent
DIPTRACE_HATCH = ROOT / "samples" / "DipTrace" / "DipTrace_hatch_Top.GTL"
DIPTRACE_TOP = ROOT / "samples" / "DipTrace" / "DipTrace_Top.gbr"
ALIS_PC_DIR = Path(r"D:\My\Temp\Python\ALIS\PC")


def _make_hatch_lines(
    count: int,
    *,
    x0: float = 1.0,
    x1: float = 11.0,
    y0: float = 1.0,
    step: float = 0.25,
    diameter: float = 0.3,
    polarity_dark: bool = True,
) -> list[go.Line]:
    aperture = ap.CircleAperture(diameter=diameter, unit=MM)
    return [
        go.Line(
            x1=x0,
            y1=y0 + i * step,
            x2=x1,
            y2=y0 + i * step,
            aperture=aperture,
            polarity_dark=polarity_dark,
            unit=MM,
        )
        for i in range(count)
    ]


def _shoelace_area(outline: list[tuple[float, float]]) -> float:
    pts = outline[:-1] if len(outline) > 1 and outline[0] == outline[-1] else outline
    total = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        total += x1 * y2 - x2 * y1
    return 0.5 * total


def _is_copper_rgb(r: int, g: int, b: int) -> bool:
    dc = abs(r - COPPER_COLOR.red()) + abs(g - COPPER_COLOR.green()) + abs(b - COPPER_COLOR.blue())
    ds = (
        abs(r - SUBSTRATE_COLOR.red())
        + abs(g - SUBSTRATE_COLOR.green())
        + abs(b - SUBSTRATE_COLOR.blue())
    )
    return dc < ds


def _binary_mask_diff_ratios(
    src_a_path: Path, src_b_path: Path, max_px: int = 512
) -> tuple[float, float]:
    """Вернуть (только_в_оригинале, только_в_нормализованном) по классификации медь/подложка."""
    src_a = load_gerber_source(src_a_path)
    src_b = load_gerber_source(src_b_path)
    renderer = CellRenderer()
    a = renderer.render(src_a, max_px=max_px).convertToFormat(QImage.Format.Format_RGBA8888)
    b = renderer.render(src_b, max_px=max_px).convertToFormat(QImage.Format.Format_RGBA8888)
    assert a.size() == b.size()
    w, h = a.width(), a.height()
    bytes_a = bytes(a.bits())
    bytes_b = bytes(b.bits())
    stride_a = a.bytesPerLine()
    stride_b = b.bytesPerLine()
    only_a = 0
    only_b = 0
    for y in range(h):
        row_a = bytes_a[y * stride_a : y * stride_a + w * 4]
        row_b = bytes_b[y * stride_b : y * stride_b + w * 4]
        for x in range(w):
            off = x * 4
            ca = _is_copper_rgb(row_a[off], row_a[off + 1], row_a[off + 2])
            cb = _is_copper_rgb(row_b[off], row_b[off + 1], row_b[off + 2])
            if ca and not cb:
                only_a += 1
            elif cb and not ca:
                only_b += 1
    total = w * h
    return only_a / total, only_b / total


def _pixel_diff_ratio(img_a: QImage, img_b: QImage) -> float:
    assert img_a.size() == img_b.size()
    a = img_a.convertToFormat(QImage.Format.Format_RGBA8888)
    b = img_b.convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = a.width(), a.height()
    assert w > 0 and h > 0
    bytes_a = bytes(a.bits())
    bytes_b = bytes(b.bits())
    stride_a = a.bytesPerLine()
    stride_b = b.bytesPerLine()
    diff = 0
    for y in range(h):
        row_a = bytes_a[y * stride_a : y * stride_a + w * 4]
        row_b = bytes_b[y * stride_b : y * stride_b + w * 4]
        for x in range(w):
            off = x * 4
            # Считаем значимое различие по цвету/альфе.
            if (
                abs(row_a[off] - row_b[off]) > 4
                or abs(row_a[off + 1] - row_b[off + 1]) > 4
                or abs(row_a[off + 2] - row_b[off + 2]) > 4
                or abs(row_a[off + 3] - row_b[off + 3]) > 4
            ):
                diff += 1
    return diff / (w * h)


def _raster_alpha_diff(src_a_path: Path, src_b_path: Path, max_px: int = 512) -> float:
    src_a = load_gerber_source(src_a_path)
    src_b = load_gerber_source(src_b_path)
    renderer = CellRenderer()
    img_a = renderer.render(src_a, max_px=max_px)
    img_b = renderer.render(src_b, max_px=max_px)
    return _pixel_diff_ratio(img_a, img_b)


def test_short_run_not_merged() -> None:
    lines = _make_hatch_lines(HATCH_MIN_RUN - 1)
    out, stats = normalize_gerber_objects(lines)
    assert stats.runs == 0
    assert stats.strokes == 0
    assert stats.regions == 0
    assert len(out) == len(lines)
    assert all(isinstance(o, go.Line) for o in out)


def test_hatch_run_merged_into_region() -> None:
    lines = _make_hatch_lines(40, x0=0.0, x1=10.0, y0=0.0, step=0.25, diameter=0.3)
    out, stats = normalize_gerber_objects(lines)
    assert stats.runs == 1
    assert stats.strokes == 40
    assert stats.regions == 1
    assert len(out) == 1
    region = out[0]
    assert isinstance(region, go.Region)
    assert region.polarity_dark is True
    assert region.outline[0] == region.outline[-1]
    # Высота: 39*0.25 + 0.3 = 10.05 мм; ширина: 10.0 + 0.3 = 10.3 мм (минус углы).
    expected_approx = 10.3 * 10.05
    area = _shoelace_area(region.outline)
    assert abs(area - expected_approx) / expected_approx < 0.01


def test_thin_trace_chain_is_not_merged() -> None:
    # 40 последовательных сегментов одной тонкой дорожки шириной в 1 диаметр.
    aperture = ap.CircleAperture(diameter=0.2, unit=MM)
    lines = [
        go.Line(
            x1=float(i) * 1.0,
            y1=0.0 if i % 2 == 0 else 0.3,
            x2=float(i + 1) * 1.0,
            y2=0.3 if i % 2 == 0 else 0.0,
            aperture=aperture,
            polarity_dark=True,
            unit=MM,
        )
        for i in range(40)
    ]
    out, stats = normalize_gerber_objects(lines)
    assert stats.runs == 0
    assert len(out) == 40
    assert all(isinstance(o, go.Line) for o in out)


def test_mixed_run_merges_fill_and_keeps_thin_trace() -> None:
    fill = _make_hatch_lines(35, x0=0.0, x1=10.0, y0=0.0, step=0.2, diameter=0.3)
    aperture = ap.CircleAperture(diameter=0.3, unit=MM)
    # Длинная отдельная дорожка той же апертурой в стороне от заливки.
    trace = [
        go.Line(
            x1=20.0 + i * 2.0,
            y1=0.0,
            x2=22.0 + i * 2.0,
            y2=0.0,
            aperture=aperture,
            polarity_dark=True,
            unit=MM,
        )
        for i in range(5)
    ]
    out, stats = normalize_gerber_objects([*fill, *trace])
    assert stats.runs == 1
    assert stats.regions == 1
    assert stats.strokes == 35
    regions = [o for o in out if isinstance(o, go.Region)]
    kept_lines = [o for o in out if isinstance(o, go.Line)]
    assert len(regions) == 1
    assert len(kept_lines) == 5


def test_run_broken_by_clear_line_flash_or_aperture() -> None:
    fill1 = _make_hatch_lines(32, x0=0.0, x1=8.0, y0=0.0, step=0.2, diameter=0.3)
    clear_cut = go.Line(
        x1=2.0,
        y1=0.0,
        x2=2.0,
        y2=8.0,
        aperture=ap.CircleAperture(diameter=0.5, unit=MM),
        polarity_dark=False,
        unit=MM,
    )
    fill2 = _make_hatch_lines(32, x0=0.0, x1=8.0, y0=12.0, step=0.2, diameter=0.3)
    flash = go.Flash(
        x=5.0,
        y=5.0,
        aperture=ap.CircleAperture(diameter=1.0, unit=MM),
        polarity_dark=True,
        unit=MM,
    )
    diff_ap = _make_hatch_lines(20, x0=0.0, x1=8.0, y0=22.0, step=0.2, diameter=0.5)
    out, stats = normalize_gerber_objects([*fill1, clear_cut, *fill2, flash, *diff_ap])
    assert stats.runs == 2
    assert stats.regions == 2
    assert isinstance(out[0], go.Region)
    assert out[1] is clear_cut
    assert isinstance(out[2], go.Region)
    assert out[3] is flash
    assert len(out) == 4 + len(diff_ap)


def test_keyhole_no_holes_single_hole_and_roundtrip() -> None:
    plain = ShapelyPolygon([(0, 0), (10, 0), (10, 10), (0, 10)])
    outline_plain = polygon_to_keyhole_outline(plain)
    assert outline_plain[0] == outline_plain[-1]
    assert _shoelace_area(outline_plain) == pytest.approx(100.0)

    with_hole = ShapelyPolygon(
        [(0, 0), (10, 0), (10, 10), (0, 10)],
        [[(3, 3), (7, 3), (7, 7), (3, 7)]],
    )
    outline = polygon_to_keyhole_outline(with_hole)
    assert outline[0] == outline[-1]
    assert _shoelace_area(outline) == pytest.approx(84.0)

    reg = go.Region(outline=outline, polarity_dark=True, unit=MM)
    gf = GerberFile(objects=[reg], import_settings=None)
    reloaded = GerberFile.from_string(gf.write_to_bytes().decode("utf-8"))
    assert len(reloaded.objects) == 1
    assert reloaded.bounding_box(unit=MM) == ((0.0, 0.0), (10.0, 10.0))


def test_keyhole_multiple_holes_shared_vertex_and_reflex_outer() -> None:
    # 4 отверстия в одной строке + шахматный ряд: несколько отверстий делят правую стенку/вершину.
    holes = [
        [(2, 2), (4, 2), (4, 4), (2, 4)],
        [(6, 2), (8, 2), (8, 4), (6, 4)],
        [(10, 2), (12, 2), (12, 4), (10, 4)],
        [(4, 6), (6, 6), (6, 8), (4, 8)],
        [(8, 6), (10, 6), (10, 8), (8, 8)],
    ]
    poly = ShapelyPolygon([(0, 0), (14, 0), (14, 10), (0, 10)], holes)
    outline = polygon_to_keyhole_outline(poly)
    assert _shoelace_area(outline) == pytest.approx(poly.area, abs=1e-5)

    # Невыпуклый U-образный контур с рефлексной вершиной на пути луча +X от выреза.
    u_outer = [
        (0, 0),
        (20, 0),
        (20, 12),
        (14, 12),
        (14, 4),
        (10, 4),
        (10, 12),
        (0, 12),
    ]
    u_holes = [
        [(2, 6), (5, 6), (5, 9), (2, 9)],
        [(6, 2), (9, 2), (9, 5), (6, 5)],
        [(16, 6), (18, 6), (18, 9), (16, 9)],
    ]
    u_poly = ShapelyPolygon(u_outer, u_holes)
    u_outline = polygon_to_keyhole_outline(u_poly)
    assert _shoelace_area(u_outline) == pytest.approx(u_poly.area, abs=1e-5)


def test_keyhole_sorting_and_duplicate_vertex_cone() -> None:
    # Несколько вырезов в неблагоприятном порядке (сначала левый, потом правый на одной Y):
    # без сортировки по убыванию X мостик левого выреза пересекает правый вырез.
    outer = [(0, 0), (12, 0), (12, 12), (0, 12)]
    holes = [
        [(1, 4), (3, 4), (3, 6), (1, 6)],
        [(5, 4), (7, 4), (7, 6), (5, 6)],
        [(9, 4), (11, 4), (11, 6), (9, 6)],
        # Вырезы выше и ниже одной общей вершины P = (12, 12), чтобы проверить угловой конус
        # при многократном вхождении P в текущий внешний контур.
        [(8, 1), (10, 1), (10, 3), (8, 3)],
        [(8, 8), (10, 8), (10, 10), (8, 10)],
        [(4, 8), (6, 8), (6, 10), (4, 10)],
    ]
    poly = ShapelyPolygon(outer, holes)
    outline = polygon_to_keyhole_outline(poly)
    assert _shoelace_area(outline) == pytest.approx(poly.area, abs=1e-5)

    # Топологическая проверка: ни один отрезок контура не проходит внутри любого выреза.
    hole_interiors = [ShapelyPolygon(h).buffer(-1e-5) for h in holes]
    for i in range(len(outline) - 1):
        seg = LineString([outline[i], outline[i + 1]])
        for hole_in in hole_interiors:
            assert not seg.intersects(hole_in), (
                f"Ребро {outline[i]}->{outline[i + 1]} пересекает внутренность выреза"
            )

    # Все вырезы, сходящиеся в одной точке (10, 10) через ступенчатый выступ:
    # проверяет выбор правильного вхождения повторяющейся вершины P по угловому конусу.
    cone_outer = [(0, 0), (12, 0), (12, 12), (0, 12)]
    cone_holes = [
        [(2, 2), (4, 2), (4, 4), (2, 4)],
        [(2, 6), (4, 6), (4, 8), (2, 8)],
        [(6, 4), (8, 4), (8, 6), (6, 6)],
    ]
    cone_poly = ShapelyPolygon(cone_outer, cone_holes)
    cone_outline = polygon_to_keyhole_outline(cone_poly)
    assert _shoelace_area(cone_outline) == pytest.approx(cone_poly.area, abs=1e-5)
    # Проверка, что последовательные рёбра не образуют запрещённых пересечений.
    assert ShapelyPolygon(cone_outline).buffer(0).area == pytest.approx(cone_poly.area, abs=1e-5)

    # Прямая проверка выбора второго вхождения повторяющейся вершины P = (10, 10)
    # после врезки первого выреза (6, 6)-(8, 8): новый вырез (2, 8)-(4, 10) лежит
    # в верхнем угловом секторе P, который принадлежит второму вхождению (idx > first).
    outer_with_bridge = [
        (0.0, 0.0),
        (10.0, 0.0),
        (10.0, 10.0),  # idx 2: конус от (8, 8) к (10, 0) — нижний сектор
        (8.0, 8.0),
        (8.0, 6.0),
        (6.0, 6.0),
        (6.0, 8.0),
        (8.0, 8.0),
        (10.0, 10.0),  # idx 8: конус от (0, 10) к (8, 8) — верхний сектор
        (0.0, 10.0),
    ]
    assert _pick_outer_occurrence(outer_with_bridge, (10.0, 10.0), (4.0, 9.5)) == 8
    assert _pick_outer_occurrence(outer_with_bridge, (10.0, 10.0), (9.0, 4.0)) == 2


def test_export_panel_gerber_caches_normalization(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0
    real_norm = gerber_io.normalize_gerber_objects

    def spy(objects: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        return real_norm(objects, **kwargs)

    monkeypatch.setattr(gerber_io, "normalize_gerber_objects", spy)

    lines = _make_hatch_lines(35)
    src = gerber_io.GerberSource(
        path=Path("mem_cache.gbr"),
        name="mem_cache.gbr",
        gerber=GerberFile(objects=lines, import_settings=None),
        width_mm=10.3,
        height_mm=8.8,
    )
    model = PanelModel(rows=2, cols=2)
    for r in range(2):
        for c in range(2):
            model.cell_at(r, c).layers[LayerId.COPPER_TOP] = src
    # Убедимся, что все 4 ячейки заняты в словаре модели.
    for r in range(2):
        for c in range(2):
            cell = model.cells.setdefault((r, c), model.cell_at(r, c))
            cell.layers[LayerId.COPPER_TOP] = src

    layout = model.compute_export_layout()
    panel = export_panel_gerber(
        layout.placements,
        layer_id=LayerId.COPPER_TOP,
        normalize_hatch=True,
    )
    assert calls == 1
    assert sum(1 for o in panel.objects if isinstance(o, go.Region)) == 4


def test_simplify_actually_compacts_hatch_contour() -> None:
    src = load_gerber_source(DIPTRACE_HATCH)
    out_simp, _ = normalize_gerber_objects(
        src.gerber.objects, simplify_tolerance_mm=SIMPLIFY_TOLERANCE_MM
    )
    out_raw, _ = normalize_gerber_objects(src.gerber.objects, simplify_tolerance_mm=0.0)
    verts_simp = sum(len(o.outline) for o in out_simp if isinstance(o, go.Region))
    verts_raw = sum(len(o.outline) for o in out_raw if isinstance(o, go.Region))
    assert verts_simp < verts_raw * 0.5


def test_non_hatched_cad_samples_are_unchanged() -> None:
    candidates = [
        ROOT / "samples" / "Altium" / "Board_Copper_Signal_Top.gbr",
        ROOT / "samples" / "KiCAD" / "555-F_Cu.gtl",
        ROOT / "samples" / "SprintLayout" / "motor ir2101_copper_top.gbr",
        ROOT / "samples" / "Multi" / "Carriage_LAS_DRV_NOflip_LasPointer_Copper_Signal_Top.gbr",
    ]
    for path in candidates:
        assert path.exists(), path
        src = load_gerber_source(path)
        out, stats = normalize_gerber_objects(src.gerber.objects)
        assert stats.runs == 0, f"Неожиданное сведение на {path.name}: {stats}"
        assert len(out) == len(src.gerber.objects)


def test_diptrace_hatch_top_integration_and_transforms(tmp_path: Path) -> None:
    assert DIPTRACE_HATCH.exists()
    src = load_gerber_source(DIPTRACE_HATCH)
    orig_count = len(src.gerber.objects)
    assert orig_count > 8000

    out_objs, stats = normalize_gerber_objects(src.gerber.objects)
    assert stats.runs >= 1
    assert stats.regions > 0
    assert len(out_objs) * 4 < orig_count
    assert len(out_objs) < 2500

    # Проверка round-trip, отключения опции, поворота 90°, зеркала и негатива.
    model = PanelModel(rows=1, cols=2)
    model.set_selected(0, 0, True)
    model.set_selected(0, 1, True)
    model.assign_files_to_selected([(DIPTRACE_HATCH, LayerId.COPPER_TOP)])
    model.rotate_cell((0, 1), 90)

    out_norm = tmp_path / "hatch_norm.gbr"
    out_raw = tmp_path / "hatch_raw.gbr"
    model.set_normalize_hatch(True)
    model.export_layer_gerber(LayerId.COPPER_TOP, out_norm)
    model.set_normalize_hatch(False)
    model.export_layer_gerber(LayerId.COPPER_TOP, out_raw)

    norm_gf = GerberFile.open(str(out_norm))
    raw_gf = GerberFile.open(str(out_raw))
    assert len(norm_gf.objects) < 5000
    assert len(raw_gf.objects) == orig_count * 2

    # Попиксельная сверка растра для одиночной платы (оригинал vs нормализованный).
    single = PanelModel(rows=1, cols=1)
    single.set_selected(0, 0, True)
    single.assign_files_to_selected([(DIPTRACE_HATCH, LayerId.COPPER_TOP)])
    single_norm = tmp_path / "single_norm.gbr"
    single.export_layer_gerber(LayerId.COPPER_TOP, single_norm)
    assert _raster_alpha_diff(DIPTRACE_HATCH, single_norm, max_px=512) < 0.005

    # Проверка режимов mirror_x и negative.
    single.set_layer_settings(LayerId.COPPER_TOP, negative=True, mirror_x=True)
    single_neg_mir = tmp_path / "single_neg_mir.gbr"
    single.export_layer_gerber(LayerId.COPPER_TOP, single_neg_mir)
    assert GerberFile.open(str(single_neg_mir)).bounding_box(unit=MM) is not None


def test_profile_layer_never_normalized(tmp_path: Path) -> None:
    # Синтетический контур из 40 линий, образующих прямоугольник с перекрытием — не должен сводиться.
    lines = _make_hatch_lines(40, x0=0.0, x1=10.0, y0=0.0, step=0.2, diameter=0.3)
    src = gerber_io.GerberSource(
        path=Path("mem_profile.gbr"),
        name="mem_profile.gbr",
        gerber=GerberFile(objects=lines, import_settings=None),
        width_mm=10.3,
        height_mm=8.1,
    )
    model = PanelModel(rows=1, cols=1)
    model.set_normalize_hatch(True)
    model.set_export_profile(True)
    model.set_selected(0, 0, True)
    model.cells[(0, 0)] = model.cell_at(0, 0)
    model.cells[(0, 0)].layers[LayerId.PROFILE] = src

    profile_path = tmp_path / "out_profile.gbr"
    model.export_layer_gerber(LayerId.PROFILE, profile_path)
    loaded = GerberFile.open(str(profile_path))
    assert len(loaded.objects) == 40
    assert all(isinstance(o, go.Line) for o in loaded.objects)

    written = model.export_bundle(tmp_path / "bundle")
    bundle_profile = tmp_path / "bundle_profile.gbr"
    assert bundle_profile in written
    loaded_bundle = GerberFile.open(str(bundle_profile))
    assert len(loaded_bundle.objects) == 40
    assert all(isinstance(o, go.Line) for o in loaded_bundle.objects)


def test_diptrace_top_full_normalization_and_alis_roundtrip(tmp_path: Path) -> None:
    assert DIPTRACE_TOP.exists()
    model = PanelModel(rows=1, cols=1)
    model.set_normalize_hatch(True)
    model.set_selected(0, 0, True)
    model.assign_files_to_selected([(DIPTRACE_TOP, LayerId.COPPER_TOP)])

    out_norm = tmp_path / "diptrace_top_norm.gbr"
    out_raw = tmp_path / "diptrace_top_raw.gbr"
    model.export_layer_gerber(LayerId.COPPER_TOP, out_norm)
    model.set_normalize_hatch(False)
    model.export_layer_gerber(LayerId.COPPER_TOP, out_raw)

    # Сам файл содержит 470 исходных go.Region (124k вершин), но 65 602 штриха
    # сводятся в 64 компактных региона, ощутимо уменьшая размер экспортируемого файла.
    assert out_norm.stat().st_size < out_raw.stat().st_size * 0.75

    orig_src = load_gerber_source(DIPTRACE_TOP)
    old_reg_verts = sum(len(o.outline) for o in orig_src.gerber.objects if isinstance(o, go.Region))
    reloaded = GerberFile.open(str(out_norm))
    assert reloaded.bounding_box(unit=MM) is not None
    new_reg_verts = sum(len(o.outline) for o in reloaded.objects if isinstance(o, go.Region))
    added_verts = new_reg_verts - old_reg_verts
    assert 0 < added_verts < 40_000, f"Неожиданное число вершин новых регионов: {added_verts}"

    # Попиксельная сверка бинарной маски медь/подложка: на 512 px 65k тонких штрихов
    # в оригинале дают муар полутонов, но замыканий изоляции (orig_sub -> norm_cop) нет.
    only_orig, only_norm = _binary_mask_diff_ratios(DIPTRACE_TOP, out_norm, max_px=512)
    assert only_norm < 0.002, f"Замкнуло подложку медью: {only_norm:.4%}"
    assert only_orig < 0.015, f"Пропала медь: {only_orig:.4%}"

    # Проверка через загрузчик ALIS (если соседний репозиторий доступен).
    if not ALIS_PC_DIR.exists():
        pytest.skip("каталог ALIS недоступен")

    sys.path.insert(0, str(ALIS_PC_DIR))
    try:
        from alis.gerber.gerber import load_gerber
        from alis.model.geometry import flatten_geometries, primitive_to_shapely
        from alis.model.hatch import merge_hatch

        res_orig = load_gerber(DIPTRACE_TOP)
        res_norm = load_gerber(out_norm)
        assert res_orig.ok is True
        assert res_norm.ok is True
        assert res_norm.diagnostics.errors == []

        merged_orig = merge_hatch(res_orig.layer).layer
        area_orig = flatten_geometries(
            (primitive_to_shapely(pr), pr.polarity) for pr in merged_orig.primitives
        ).area
        area_norm = flatten_geometries(
            (primitive_to_shapely(pr), pr.polarity) for pr in res_norm.layer.primitives
        ).area
        assert area_orig > 0.0
        rel_diff = abs(area_norm - area_orig) / area_orig
        assert rel_diff < 0.001, f"Расхождение площади в ALIS: {rel_diff:.4%}"
    finally:
        sys.path.remove(str(ALIS_PC_DIR))
