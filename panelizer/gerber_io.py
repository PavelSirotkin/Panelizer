"""Загрузка, проверка, преобразование и экспорт Gerber-файлов через gerbonara."""

from __future__ import annotations

import copy
import dataclasses
import math
import re
import warnings
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gerbonara import GerberFile
from gerbonara import apertures as ap
from gerbonara import graphic_objects as go
from gerbonara import graphic_primitives as gp
from gerbonara.rs274x import FileSettings
from gerbonara.utils import MM

__all__ = [
    "EXPORT_SETTINGS",
    "FIDUCIAL_DIAMETER_MM",
    "FIDUCIAL_MARGIN_MM",
    "GerberLoadError",
    "GerberSource",
    "export_panel_gerber",
    "load_gerber_source",
    "mirror_object_x",
    "read_gerber_text",
    "transform_cell_objects",
    "write_fiducials_excellon",
]

EXPORT_SETTINGS = FileSettings(unit=MM, number_format=(4, 6))
FIDUCIAL_DIAMETER_MM = 0.5
FIDUCIAL_MARGIN_MM = 3.0

_FS_RE = re.compile(r"%FS([LT])([AI])X(\d)(\d)Y(\d)(\d)\*%")
_MO_RE = re.compile(r"%MO(MM|IN)\*%")
_ADD_RE = re.compile(r"%ADD(\d+)")
_APERTURE_SELECT_RE = re.compile(r"^D(\d+)\*$")
_OPERATION_CODES = frozenset({1, 2, 3})
_SR_RE = re.compile(r"%SR[XY]")
_AB_RE = re.compile(r"%AB")

_OBSOLETE_UNIT_CODES = ("G70", "G71")
_OBSOLETE_SAFE = {
    "G54": "выбор апертуры старого стиля",
    "G55": "подготовка вспышки",
    "G70": "единицы — дюймы",
    "G71": "единицы — миллиметры",
    "G90": "абсолютные координаты",
    "M00": "останов программы",
    "M01": "необязательный останов",
}


class GerberLoadError(ValueError):
    """Ошибка чтения или проверки Gerber-файла с привязкой к строке."""

    def __init__(
        self,
        message: str,
        *,
        line: int | None = None,
        command: str | None = None,
    ) -> None:
        self.message = message
        self.line = line
        self.command = command
        prefix = f"строка {line}: " if line is not None else ""
        suffix = f" [{command}]" if command else ""
        super().__init__(f"{prefix}{message}{suffix}")


@dataclass(frozen=True, slots=True)
class GerberSource:
    """Нормализованный исходный Gerber-слой в миллиметрах от (0, 0)."""

    path: Path
    name: str
    gerber: GerberFile
    width_mm: float
    height_mm: float
    warnings: tuple[str, ...] = ()


def read_gerber_text(path: Path) -> str:
    """Прочитать текст Gerber: сначала UTF-8, затем CP1251 (для русских экспортов DipTrace)."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise GerberLoadError(f"файл не читается: {exc}") from exc

    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return raw.decode("cp1251")
        except UnicodeDecodeError:
            return raw.decode("utf-8", errors="replace")


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _prescan_gerber(text: str) -> list[str]:
    """Проверить обязательные заголовки и запрещённые команды до разбора библиотекой."""
    warn_list: list[str] = []

    match = _FS_RE.search(text)
    if match is None:
        if "%FS" in text:
            raise GerberLoadError(
                "заголовок %FS нечитаем: поддержан только вид %FSLAX<n><m>Y<n><m>*%",
                line=_line_of(text, text.index("%FS")),
                command="%FS",
            )
        raise GerberLoadError("отсутствует обязательный заголовок %FS", command="%FS")

    zeros, notation, x_int, x_dec, y_int, y_dec = match.groups()
    fs_line = _line_of(text, match.start())
    if zeros != "L" or notation != "A":
        raise GerberLoadError(
            f"%FS{zeros}{notation}: поддержан только LA "
            "(ведущие нули опущены, абсолютные координаты)",
            line=fs_line,
            command=match.group(0),
        )
    if int(x_int) > 4 or int(y_int) > 4 or int(x_dec) > 6 or int(y_dec) > 6:
        raise GerberLoadError(
            f"разрядность {x_int}.{x_dec}/{y_int}.{y_dec} превышает предел 4.6",
            line=fs_line,
            command=match.group(0),
        )

    has_mo = _MO_RE.search(text) is not None
    has_old_unit = False

    defined = {int(n) for n in _ADD_RE.findall(text)}
    used: list[tuple[int, int]] = []
    region_open = False
    region_line = 0

    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith(("G04", "%T")):
            continue

        if "G74" in line:
            raise GerberLoadError(
                "одноквадрантный режим дуг G74 не поддержан; требуется G75",
                line=number,
                command="G74",
            )
        if _SR_RE.search(line):
            raise GerberLoadError(
                "блок-повтор %SR не поддержан: повторы были бы потеряны молча",
                line=number,
                command="%SR",
            )
        if _AB_RE.search(line):
            raise GerberLoadError(
                "блочная апертура %AB не поддержана",
                line=number,
                command="%AB",
            )
        if line.startswith("G91"):
            raise GerberLoadError(
                "относительные координаты G91 не поддержаны; требуются абсолютные",
                line=number,
                command="G91",
            )

        if "G36" in line:
            region_open = True
            region_line = number
        if "G37" in line:
            region_open = False

        sel = _APERTURE_SELECT_RE.match(line)
        if sel is not None:
            code = int(sel.group(1))
            if code not in _OPERATION_CODES:
                used.append((code, number))

        for command, meaning in _OBSOLETE_SAFE.items():
            if line.startswith(command):
                if command in _OBSOLETE_UNIT_CODES:
                    has_old_unit = True
                warn_list.append(f"строка {number}: устаревшая команда {command} ({meaning})")

    if not has_mo and not has_old_unit:
        raise GerberLoadError("отсутствует обязательный заголовок %MO (единицы)", command="%MO")

    if region_open:
        raise GerberLoadError(
            "область G36 не закрыта командой G37",
            line=region_line,
            command="G36",
        )

    if used and not defined:
        raise GerberLoadError(
            "файл в формате RS-274D: апертуры выбираются, но не определены через %ADD",
            line=used[0][1],
            command=f"D{used[0][0]}",
        )

    for number, line_no in used:
        if number not in defined:
            raise GerberLoadError(
                f"апертура D{number} выбрана, но не определена через %ADD",
                line=line_no,
                command=f"D{number}",
            )

    return warn_list


def _to_mm(obj: Any) -> Any:
    """Перевести объект gerbonara в мм (обход бага Region.convert_to в gerbonara 1.6.3)."""
    if isinstance(obj, go.Region):
        if obj.unit == MM:
            return go.Region(
                outline=[(float(x), float(y)) for x, y in obj.outline],
                arc_centers=copy.deepcopy(obj.arc_centers),
                polarity_dark=bool(obj.polarity_dark),
                unit=MM,
            )
        conv = obj.unit.convert_to
        outline = [(float(conv(MM, x)), float(conv(MM, y))) for x, y in obj.outline]
        arc_centers = [
            None
            if entry is None or entry[1][0] is None or entry[1][1] is None
            else (bool(entry[0]), (float(conv(MM, entry[1][0])), float(conv(MM, entry[1][1]))))
            for entry in obj.arc_centers
        ]
        return go.Region(
            outline=outline,
            arc_centers=arc_centers,
            polarity_dark=bool(obj.polarity_dark),
            unit=MM,
        )
    return copy.deepcopy(obj.converted(MM))


def load_gerber_source(path: Path | str) -> GerberSource:
    """Загрузить Gerber-файл, перевести в мм и нормализовать габарит к (0, 0)."""
    file_path = Path(path)
    text = read_gerber_text(file_path)
    warn_list = _prescan_gerber(text)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            parsed = GerberFile.from_string(text, filename=file_path.name)
        except Exception as exc:
            raise GerberLoadError(f"библиотека разбора отвергла файл: {exc}") from exc

    for rec in caught:
        warn_list.append(str(rec.message))

    if not parsed.objects:
        raise GerberLoadError("файл не содержит геометрии")

    mm_objects = [_to_mm(obj) for obj in parsed.objects]
    normalized = GerberFile(objects=mm_objects, import_settings=None)
    bbox = normalized.bounding_box(unit=MM)
    if bbox is None:
        raise GerberLoadError("не удалось вычислить габарит файла")

    (min_x, min_y), (max_x, max_y) = bbox
    width_mm = max_x - min_x
    height_mm = max_y - min_y
    if width_mm <= 0.0 and height_mm <= 0.0:
        raise GerberLoadError("файл имеет нулевой габарит")

    normalized.offset(-min_x, -min_y, unit=MM)

    return GerberSource(
        path=file_path.resolve(),
        name=file_path.name,
        gerber=normalized,
        width_mm=float(width_mm),
        height_mm=float(height_mm),
        warnings=tuple(warn_list),
    )


def _mirror_arc_centers(
    arc_centers: list[tuple[bool, tuple[float, float]] | None] | None,
    width_mm: float,
) -> list[tuple[bool, tuple[float, float]] | None] | None:
    if arc_centers is None:
        return None
    mirrored: list[tuple[bool, tuple[float, float]] | None] = []
    for entry in arc_centers:
        if entry is None or entry[1][0] is None or entry[1][1] is None:
            mirrored.append(None)
        else:
            clockwise, (cx, cy) = entry
            mirrored.append((not clockwise, (width_mm - cx, cy)))
    return mirrored


def _mirror_primitive_x(primitive: Any, width_mm: float) -> Any | None:
    polarity = bool(primitive.polarity_dark)

    if isinstance(primitive, gp.Circle):
        diameter = 2.0 * float(primitive.r)
        if diameter <= 0.0:
            return None
        return go.Flash(
            x=width_mm - float(primitive.x),
            y=float(primitive.y),
            aperture=ap.CircleAperture(diameter=diameter, unit=MM),
            polarity_dark=polarity,
            unit=MM,
        )

    if isinstance(primitive, gp.Rectangle):
        w = float(primitive.w)
        h = float(primitive.h)
        if w <= 0.0 or h <= 0.0:
            return None
        rotation = float(primitive.rotation)
        cx = float(primitive.x)
        cy = float(primitive.y)
        if abs(rotation) < 1e-12:
            return go.Flash(
                x=width_mm - cx,
                y=cy,
                aperture=ap.RectangleAperture(w=w, h=h, unit=MM),
                polarity_dark=polarity,
                unit=MM,
            )
        half_w, half_h = w / 2.0, h / 2.0
        cos_r, sin_r = math.cos(rotation), math.sin(rotation)
        corners = [
            (
                width_mm - (cx + lx * cos_r - ly * sin_r),
                cy + lx * sin_r + ly * cos_r,
            )
            for lx, ly in (
                (-half_w, -half_h),
                (half_w, -half_h),
                (half_w, half_h),
                (-half_w, half_h),
            )
        ]
        return go.Region(outline=corners, polarity_dark=polarity, unit=MM)

    if isinstance(primitive, gp.Line):
        width = float(primitive.width)
        if width <= 0.0:
            return None
        return go.Line(
            x1=width_mm - float(primitive.x1),
            y1=float(primitive.y1),
            x2=width_mm - float(primitive.x2),
            y2=float(primitive.y2),
            aperture=ap.CircleAperture(diameter=width, unit=MM),
            polarity_dark=polarity,
            unit=MM,
        )

    if isinstance(primitive, gp.Arc):
        width = float(primitive.width)
        if width <= 0.0:
            return None
        # В graphic_primitives.Arc центр (cx, cy) задан в АБСОЛЮТНЫХ координатах;
        # в graphic_objects.Arc — ОТНОСИТЕЛЬНО (x1, y1).
        x1 = float(primitive.x1)
        y1 = float(primitive.y1)
        x2 = float(primitive.x2)
        y2 = float(primitive.y2)
        abs_cx = float(primitive.cx)
        abs_cy = float(primitive.cy)
        new_x1 = width_mm - x1
        new_cx_abs = width_mm - abs_cx
        return go.Arc(
            x1=new_x1,
            y1=y1,
            x2=width_mm - x2,
            y2=y2,
            cx=new_cx_abs - new_x1,
            cy=abs_cy - y1,
            clockwise=not bool(primitive.clockwise),
            aperture=ap.CircleAperture(diameter=width, unit=MM),
            polarity_dark=polarity,
            unit=MM,
        )

    if isinstance(primitive, gp.ArcPoly):
        outline = [(width_mm - float(x), float(y)) for x, y in primitive.outline]
        arc_centers = _mirror_arc_centers(primitive.arc_centers, width_mm)
        return go.Region(
            outline=outline,
            arc_centers=arc_centers,
            polarity_dark=polarity,
            unit=MM,
        )

    raise GerberLoadError(
        f"неподдержанный примитив при зеркалировании: {type(primitive).__name__}"
    )


def mirror_object_x(obj: Any, width_mm: float) -> list[Any]:
    """Отразить один объект gerbonara по горизонтали (x' = width_mm - x)."""
    mm_obj = _to_mm(obj)

    if isinstance(mm_obj, go.Line):
        if isinstance(mm_obj.aperture, (ap.ApertureMacroInstance, ap.PolygonAperture)):
            result = []
            for prim in mm_obj.to_primitives(unit=MM):
                converted = _mirror_primitive_x(prim, width_mm)
                if converted is not None:
                    result.append(converted)
            return result
        return [
            go.Line(
                x1=width_mm - float(mm_obj.x1),
                y1=float(mm_obj.y1),
                x2=width_mm - float(mm_obj.x2),
                y2=float(mm_obj.y2),
                aperture=copy.deepcopy(mm_obj.aperture),
                polarity_dark=bool(mm_obj.polarity_dark),
                unit=MM,
            )
        ]

    if isinstance(mm_obj, go.Arc):
        # В graphic_objects.Arc (cx, cy) — смещение относительно (x1, y1).
        return [
            go.Arc(
                x1=width_mm - float(mm_obj.x1),
                y1=float(mm_obj.y1),
                x2=width_mm - float(mm_obj.x2),
                y2=float(mm_obj.y2),
                cx=-float(mm_obj.cx),
                cy=float(mm_obj.cy),
                clockwise=not bool(mm_obj.clockwise),
                aperture=copy.deepcopy(mm_obj.aperture),
                polarity_dark=bool(mm_obj.polarity_dark),
                unit=MM,
            )
        ]

    if isinstance(mm_obj, go.Region):
        outline = [(width_mm - float(x), float(y)) for x, y in mm_obj.outline]
        arc_centers = _mirror_arc_centers(mm_obj.arc_centers, width_mm)
        return [
            go.Region(
                outline=outline,
                arc_centers=arc_centers,
                polarity_dark=bool(mm_obj.polarity_dark),
                unit=MM,
            )
        ]

    if isinstance(mm_obj, go.Flash):
        aperture = mm_obj.aperture
        if isinstance(aperture, (ap.CircleAperture, ap.RectangleAperture, ap.ObroundAperture)):
            return [
                go.Flash(
                    x=width_mm - float(mm_obj.x),
                    y=float(mm_obj.y),
                    aperture=copy.deepcopy(aperture),
                    polarity_dark=bool(mm_obj.polarity_dark),
                    unit=MM,
                )
            ]
        if isinstance(aperture, ap.PolygonAperture):
            mirrored_ap = dataclasses.replace(
                copy.deepcopy(aperture),
                rotation=(math.pi - float(aperture.rotation)) % (2.0 * math.pi),
            )
            return [
                go.Flash(
                    x=width_mm - float(mm_obj.x),
                    y=float(mm_obj.y),
                    aperture=mirrored_ap,
                    polarity_dark=bool(mm_obj.polarity_dark),
                    unit=MM,
                )
            ]
        # Макроапертуры и прочие нестандартные — разворачиваем в примитивы и отражаем каждый.
        result = []
        for prim in mm_obj.to_primitives(unit=MM):
            converted = _mirror_primitive_x(prim, width_mm)
            if converted is not None:
                result.append(converted)
        return result

    raise GerberLoadError(f"неподдержанный объект при зеркалировании: {type(mm_obj).__name__}")


def transform_cell_objects(
    source: GerberSource,
    *,
    mirror_x: bool,
    negative: bool,
    negative_margin_mm: float,
    offset_x_mm: float,
    offset_y_mm: float,
) -> list[Any]:
    """Подготовить список объектов одной ячейки с учётом зеркала, негатива и смещения."""
    if negative_margin_mm < 0.0:
        raise ValueError("отступ негатива не может быть отрицательным")

    objects: list[Any] = []
    if mirror_x:
        for obj in source.gerber.objects:
            objects.extend(mirror_object_x(obj, source.width_mm))
    else:
        for obj in source.gerber.objects:
            objects.append(_to_mm(obj))

    if negative:
        margin = float(negative_margin_mm)
        for obj in objects:
            if margin != 0.0:
                obj.offset(margin, margin, unit=MM)
            obj.polarity_dark = not bool(obj.polarity_dark)

        background = go.Region.from_rectangle(
            0.0,
            0.0,
            source.width_mm + 2.0 * margin,
            source.height_mm + 2.0 * margin,
            unit=MM,
        )
        background.polarity_dark = True
        objects.insert(0, background)

    if offset_x_mm != 0.0 or offset_y_mm != 0.0:
        for obj in objects:
            obj.offset(offset_x_mm, offset_y_mm, unit=MM)

    return objects


def export_panel_gerber(
    placements: Iterable[Any],
    output_path: Path | str | None = None,
    *,
    fiducials: Sequence[tuple[float, float]] = (),
    fiducial_diameter_mm: float = FIDUCIAL_DIAMETER_MM,
) -> GerberFile:
    """Собрать плоский RS-274X Gerber из размещённых ячеек и при необходимости сохранить."""
    all_objects: list[Any] = []
    for placement in placements:
        cell = placement.cell
        if cell.source is None:
            continue
        all_objects.extend(
            transform_cell_objects(
                cell.source,
                mirror_x=cell.mirror_x,
                negative=cell.negative,
                negative_margin_mm=cell.negative_margin_mm,
                offset_x_mm=placement.content_x_mm,
                offset_y_mm=placement.content_y_mm,
            )
        )

    if fiducials:
        fid_aperture = ap.CircleAperture(diameter=fiducial_diameter_mm, unit=MM)
        for fx, fy in fiducials:
            all_objects.append(
                go.Flash(
                    x=float(fx),
                    y=float(fy),
                    aperture=copy.deepcopy(fid_aperture),
                    polarity_dark=True,
                    unit=MM,
                )
            )

    panel = GerberFile(objects=all_objects, import_settings=None)
    panel.dedup_apertures(EXPORT_SETTINGS)

    if output_path is not None:
        dest = Path(output_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        raw = panel.write_to_bytes(settings=EXPORT_SETTINGS, drop_comments=True).decode("utf-8")
        # В gerbonara 1.6.3 'G75' пишется без завершающей '*' — чиним по стандарту RS-274X.
        fixed_lines = ["G75*" if line == "G75" else line for line in raw.splitlines()]
        dest.write_text("\n".join(fixed_lines) + "\n", encoding="utf-8")

    return panel


def write_fiducials_excellon(
    fiducials: Sequence[tuple[float, float]],
    output_path: Path | str,
    *,
    diameter_mm: float = FIDUCIAL_DIAMETER_MM,
) -> Path:
    """Записать Excellon-файл реперных отверстий в мм с явными десятичными точками."""
    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "M48",
        ";Panelizer auto-fiducials",
        "FMAT,2",
        "METRIC,TZ",
        "G90",
        f"T01C{diameter_mm:.3f}",
        "%",
        "G05",
        "T01",
    ]
    for fx, fy in fiducials:
        lines.append(f"X{fx:.4f}Y{fy:.4f}")
    lines.extend(["T00", "M30"])
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return dest
