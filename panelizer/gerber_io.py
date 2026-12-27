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
from typing import Any, Literal

from gerbonara import ExcellonFile, GerberFile
from gerbonara import apertures as ap
from gerbonara import graphic_objects as go
from gerbonara import graphic_primitives as gp
from gerbonara.cam import FileSettings as CamFileSettings
from gerbonara.rs274x import FileSettings
from gerbonara.utils import MM, Inch

from .hatch import normalize_gerber_objects
from .layers import LAYER_META, LayerId

__all__ = [
    "EXPORT_SETTINGS",
    "FIDUCIAL_DIAMETER_MM",
    "FIDUCIAL_MARGIN_MM",
    "DrillHole",
    "DrillSlot",
    "DrillSource",
    "GerberLoadError",
    "GerberSource",
    "detect_file_kind",
    "export_panel_gerber",
    "export_panel_profile_gerber",
    "load_excellon_source",
    "load_gerber_source",
    "merge_drill_sources",
    "mirror_object_x",
    "read_gerber_text",
    "rotate_object_cw",
    "transform_cell_drill",
    "transform_cell_objects",
    "write_fiducials_excellon",
    "write_panel_excellon",
    "write_panel_slots_excellon",
]

EXPORT_SETTINGS = FileSettings(unit=MM, number_format=(4, 6))
FIDUCIAL_DIAMETER_MM = 0.5
FIDUCIAL_MARGIN_MM = 3.0

_EXCELLON_EXTS = frozenset({".drl", ".xln", ".exc", ".txt"})
_EXCELLON_TOOL_RE = re.compile(r"^T\d+.*C[\d.]+", re.MULTILINE)
_FORMAT_LINE_RE = re.compile(r"format", re.IGNORECASE)
_FORMAT_DIGITS_RE = re.compile(r"(\d)[.:,](\d)")
_HEADER_SCAN_LINES = 30
_TYPICAL_EXCELLON_FORMATS = ((3, 3), (2, 4), (3, 2), (2, 3))
_ZERO_MARKERS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"TRAILING\s+ZEROS\s+INCLUDED"), "leading"),
    (re.compile(r"LEADING\s+ZEROS\s+INCLUDED"), "trailing"),
    (re.compile(r"SUPPRESS\w*\s+LEADING"), "leading"),
    (re.compile(r"SUPPRESS\w*\s+TRAILING"), "trailing"),
    (re.compile(r"\bLZ\b"), "leading"),
    (re.compile(r"\bTZ\b"), "trailing"),
)
_FIT_MARGIN_MM = 5.0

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
    #: Исходный нижний-левый угол в координатах CAD (мм) до нормализации.
    #: Нужен для точного совмещения со сверловкой Excellon.
    origin_x_mm: float = 0.0
    origin_y_mm: float = 0.0


@dataclass(frozen=True, slots=True)
class DrillHole:
    """Круглое отверстие Excellon в миллиметрах."""

    x_mm: float
    y_mm: float
    diameter_mm: float


@dataclass(frozen=True, slots=True)
class DrillSlot:
    """Паз (слот G85) Excellon в миллиметрах."""

    x1_mm: float
    y1_mm: float
    x2_mm: float
    y2_mm: float
    diameter_mm: float


@dataclass(frozen=True, slots=True)
class DrillSource:
    """Загруженный файл сверловки Excellon в исходных координатах CAD (мм)."""

    path: Path
    name: str
    holes: tuple[DrillHole, ...]
    slots: tuple[DrillSlot, ...]
    origin_x_mm: float
    origin_y_mm: float
    width_mm: float
    height_mm: float
    warnings: tuple[str, ...] = ()

    @property
    def total_count(self) -> int:
        return len(self.holes) + len(self.slots)


def detect_file_kind(
    path: Path | str,
    text: str | None = None,
) -> Literal["gerber", "excellon"]:
    """Определить тип файла по содержимому (с запасным вариантом по расширению)."""
    file_path = Path(path)
    content = text if text is not None else read_gerber_text(file_path)

    if _FS_RE.search(content) or _ADD_RE.search(content) or _MO_RE.search(content):
        return "gerber"

    upper = "\n".join(content.splitlines()[:_HEADER_SCAN_LINES]).upper()
    if "M48" in upper or (
        ("METRIC" in upper or "INCH" in upper) and _EXCELLON_TOOL_RE.search(upper)
    ):
        return "excellon"

    if file_path.suffix.lower() in _EXCELLON_EXTS:
        return "excellon"
    return "gerber"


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
        origin_x_mm=float(min_x),
        origin_y_mm=float(min_y),
    )


def _excellon_header_lines(text: str) -> list[str]:
    lines: list[str] = []
    for line in text.splitlines()[:_HEADER_SCAN_LINES]:
        if line.strip() == "%":
            break
        lines.append(line)
    return lines


def _excellon_declared_format(text: str) -> tuple[int, int] | None:
    for line in _excellon_header_lines(text):
        if _FORMAT_LINE_RE.search(line) is None:
            continue
        digits = _FORMAT_DIGITS_RE.search(line)
        if digits is not None:
            return int(digits.group(1)), int(digits.group(2))
    return None


def _excellon_declared_zeros(text: str) -> str | None:
    header = "\n".join(_excellon_header_lines(text)).upper()
    for pattern, mode in _ZERO_MARKERS:
        if pattern.search(header):
            return mode
    return None


def _excellon_candidate_settings(
    text: str,
    formats: tuple[tuple[int, int], ...] = _TYPICAL_EXCELLON_FORMATS,
) -> list[CamFileSettings]:
    upper = "\n".join(_excellon_header_lines(text)).upper()
    if "METRIC" in upper:
        units = [MM]
    elif "INCH" in upper:
        units = [Inch]
    else:
        units = [MM, Inch]
    zeros = _excellon_declared_zeros(text) or "leading"
    return [
        CamFileSettings(unit=unit, zeros=zeros, number_format=fmt)
        for unit in units
        for fmt in formats
    ]


def _extract_drill_geometry(
    parsed: ExcellonFile,
) -> tuple[list[DrillHole], list[DrillSlot], float, float, float, float]:
    holes: list[DrillHole] = []
    slots: list[DrillSlot] = []
    min_x = math.inf
    min_y = math.inf
    max_x = -math.inf
    max_y = -math.inf

    for obj in parsed.objects:
        if not hasattr(obj, "tool") or obj.tool is None:
            continue
        diam_mm = float(obj.tool.unit.convert_to(MM, float(obj.tool.diameter)))
        if diam_mm <= 0.0:
            continue
        radius = diam_mm / 2.0
        conv = obj.unit.convert_to
        if isinstance(obj, go.Flash):
            x_mm = float(conv(MM, float(obj.x)))
            y_mm = float(conv(MM, float(obj.y)))
            holes.append(DrillHole(x_mm=x_mm, y_mm=y_mm, diameter_mm=diam_mm))
            min_x = min(min_x, x_mm - radius)
            max_x = max(max_x, x_mm + radius)
            min_y = min(min_y, y_mm - radius)
            max_y = max(max_y, y_mm + radius)
        elif isinstance(obj, go.Line):
            x1_mm = float(conv(MM, float(obj.x1)))
            y1_mm = float(conv(MM, float(obj.y1)))
            x2_mm = float(conv(MM, float(obj.x2)))
            y2_mm = float(conv(MM, float(obj.y2)))
            slots.append(
                DrillSlot(
                    x1_mm=x1_mm,
                    y1_mm=y1_mm,
                    x2_mm=x2_mm,
                    y2_mm=y2_mm,
                    diameter_mm=diam_mm,
                )
            )
            min_x = min(min_x, x1_mm - radius, x2_mm - radius)
            max_x = max(max_x, x1_mm + radius, x2_mm + radius)
            min_y = min(min_y, y1_mm - radius, y2_mm - radius)
            max_y = max(max_y, y1_mm + radius, y2_mm + radius)

    return holes, slots, min_x, min_y, max_x, max_y


def _parse_excellon_attempt(
    text: str,
    filename: str,
    settings: CamFileSettings | None,
) -> tuple[ExcellonFile | None, list[str], str | None]:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            parsed = ExcellonFile.from_string(
                text,
                filename=filename,
                settings=settings,
            )
        except Exception as exc:
            return None, [], str(exc)
    return parsed, [str(rec.message) for rec in caught], None


def _bbox_fits(
    drill_bbox: tuple[float, float, float, float],
    ref_bbox: tuple[float, float, float, float],
) -> bool:
    d_min_x, d_min_y, d_max_x, d_max_y = drill_bbox
    r_min_x, r_min_y, r_max_x, r_max_y = ref_bbox
    return (
        d_min_x >= r_min_x - _FIT_MARGIN_MM
        and d_min_y >= r_min_y - _FIT_MARGIN_MM
        and d_max_x <= r_max_x + _FIT_MARGIN_MM
        and d_max_y <= r_max_y + _FIT_MARGIN_MM
    )


def load_excellon_source(
    path: Path | str,
    *,
    reference_bbox_mm: tuple[float, float, float, float] | None = None,
) -> DrillSource:
    """Загрузить файл сверловки Excellon в мм с сохранением исходной СК CAD."""
    file_path = Path(path)
    text = read_gerber_text(file_path)

    parsed, warn_list, last_err = _parse_excellon_attempt(text, file_path.name, None)
    if parsed is None:
        declared = _excellon_declared_format(text)
        formats = (declared,) if declared is not None else _TYPICAL_EXCELLON_FORMATS
        best: tuple[ExcellonFile, list[str]] | None = None
        fallback: tuple[ExcellonFile, list[str]] | None = None
        for settings in _excellon_candidate_settings(text, formats=formats):
            cand, cand_warns, err = _parse_excellon_attempt(text, file_path.name, settings)
            if cand is None:
                last_err = err or last_err
                continue
            holes, slots, min_x, min_y, max_x, max_y = _extract_drill_geometry(cand)
            if not holes and not slots:
                continue
            if fallback is None:
                fallback = (cand, cand_warns)
            if reference_bbox_mm is not None and _bbox_fits(
                (min_x, min_y, max_x, max_y), reference_bbox_mm
            ):
                best = (cand, cand_warns)
                break
        chosen = best if best is not None else fallback
        if chosen is None:
            detail = f": {last_err}" if last_err else ""
            raise GerberLoadError(f"не удалось разобрать файл сверловки Excellon{detail}")
        parsed, warn_list = chosen
        if declared is None:
            warn_list.append("разрядность Excellon не объявлена; формат подобран автоматически")

    holes, slots, min_x, min_y, max_x, max_y = _extract_drill_geometry(parsed)
    if not holes and not slots:
        raise GerberLoadError("файл сверловки не содержит отверстий")

    return DrillSource(
        path=file_path.resolve(),
        name=file_path.name,
        holes=tuple(holes),
        slots=tuple(slots),
        origin_x_mm=float(min_x),
        origin_y_mm=float(min_y),
        width_mm=float(max(0.0, max_x - min_x)),
        height_mm=float(max(0.0, max_y - min_y)),
        warnings=tuple(warn_list),
    )


def merge_drill_sources(sources: Sequence[DrillSource]) -> DrillSource:
    """Объединить несколько файлов сверловки одной ячейки (отверстия + пазы)."""
    if not sources:
        raise ValueError("нет файлов сверловки для объединения")
    if len(sources) == 1:
        return sources[0]

    holes: list[DrillHole] = []
    slots: list[DrillSlot] = []
    warns: list[str] = []
    min_x = math.inf
    min_y = math.inf
    max_x = -math.inf
    max_y = -math.inf

    for src in sources:
        holes.extend(src.holes)
        slots.extend(src.slots)
        warns.extend(src.warnings)
        min_x = min(min_x, src.origin_x_mm)
        min_y = min(min_y, src.origin_y_mm)
        max_x = max(max_x, src.origin_x_mm + src.width_mm)
        max_y = max(max_y, src.origin_y_mm + src.height_mm)

    name = " + ".join(src.name for src in sources)
    return DrillSource(
        path=sources[0].path,
        name=name,
        holes=tuple(holes),
        slots=tuple(slots),
        origin_x_mm=float(min_x),
        origin_y_mm=float(min_y),
        width_mm=float(max(0.0, max_x - min_x)),
        height_mm=float(max(0.0, max_y - min_y)),
        warnings=tuple(warns),
    )


def _normalize_rotation(angle_deg: int) -> int:
    if angle_deg % 90 != 0:
        raise ValueError(f"угол поворота должен быть кратен 90° (получено {angle_deg}°)")
    return angle_deg % 360


def _rotate_point_cw(
    x: float,
    y: float,
    width_mm: float,
    height_mm: float,
    angle_deg: int,
) -> tuple[float, float]:
    angle = _normalize_rotation(angle_deg)
    if angle == 0:
        return (x, y)
    if angle == 90:
        return (y, width_mm - x)
    if angle == 180:
        return (width_mm - x, height_mm - y)
    return (height_mm - y, x)


def _rotate_vector_cw(dx: float, dy: float, angle_deg: int) -> tuple[float, float]:
    angle = _normalize_rotation(angle_deg)
    if angle == 0:
        return (dx, dy)
    if angle == 90:
        return (dy, -dx)
    if angle == 180:
        return (-dx, -dy)
    return (-dy, dx)


def _rotate_arc_centers_cw(
    arc_centers: list[tuple[bool, tuple[float, float]] | None] | None,
    width_mm: float,
    height_mm: float,
    angle_deg: int,
) -> list[tuple[bool, tuple[float, float]] | None] | None:
    if arc_centers is None:
        return None
    rotated: list[tuple[bool, tuple[float, float]] | None] = []
    for entry in arc_centers:
        if entry is None or entry[1][0] is None or entry[1][1] is None:
            rotated.append(None)
        else:
            clockwise, (cx, cy) = entry
            nx, ny = _rotate_point_cw(float(cx), float(cy), width_mm, height_mm, angle_deg)
            rotated.append((bool(clockwise), (nx, ny)))
    return rotated


def _rotate_aperture_cw(aperture: Any, angle_deg: int) -> Any:
    angle = _normalize_rotation(angle_deg)
    copied = copy.deepcopy(aperture)
    if angle == 0 or isinstance(copied, ap.CircleAperture):
        return copied
    if isinstance(copied, (ap.RectangleAperture, ap.ObroundAperture)):
        if angle in (90, 270):
            return dataclasses.replace(copied, w=copied.h, h=copied.w)
        return copied
    if isinstance(copied, ap.PolygonAperture):
        return dataclasses.replace(
            copied,
            rotation=(float(copied.rotation) - math.radians(angle)) % (2.0 * math.pi),
        )
    return copied


def _rotate_primitive_cw(
    primitive: Any,
    width_mm: float,
    height_mm: float,
    angle_deg: int,
) -> Any | None:
    angle = _normalize_rotation(angle_deg)
    polarity = bool(primitive.polarity_dark)

    if isinstance(primitive, gp.Circle):
        diameter = 2.0 * float(primitive.r)
        if diameter <= 0.0:
            return None
        nx, ny = _rotate_point_cw(
            float(primitive.x), float(primitive.y), width_mm, height_mm, angle
        )
        return go.Flash(
            x=nx,
            y=ny,
            aperture=ap.CircleAperture(diameter=diameter, unit=MM),
            polarity_dark=polarity,
            unit=MM,
        )

    if isinstance(primitive, gp.Rectangle):
        w = float(primitive.w)
        h = float(primitive.h)
        if w <= 0.0 or h <= 0.0:
            return None
        nx, ny = _rotate_point_cw(
            float(primitive.x), float(primitive.y), width_mm, height_mm, angle
        )
        rotation = float(primitive.rotation) - math.radians(angle)
        if abs(math.sin(rotation)) < 1e-12:
            return go.Flash(
                x=nx,
                y=ny,
                aperture=ap.RectangleAperture(w=w, h=h, unit=MM),
                polarity_dark=polarity,
                unit=MM,
            )
        if abs(math.cos(rotation)) < 1e-12:
            return go.Flash(
                x=nx,
                y=ny,
                aperture=ap.RectangleAperture(w=h, h=w, unit=MM),
                polarity_dark=polarity,
                unit=MM,
            )
        half_w, half_h = w / 2.0, h / 2.0
        cos_r, sin_r = math.cos(rotation), math.sin(rotation)
        corners = [
            (
                nx + lx * cos_r - ly * sin_r,
                ny + lx * sin_r + ly * cos_r,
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
        nx1, ny1 = _rotate_point_cw(
            float(primitive.x1), float(primitive.y1), width_mm, height_mm, angle
        )
        nx2, ny2 = _rotate_point_cw(
            float(primitive.x2), float(primitive.y2), width_mm, height_mm, angle
        )
        return go.Line(
            x1=nx1,
            y1=ny1,
            x2=nx2,
            y2=ny2,
            aperture=ap.CircleAperture(diameter=width, unit=MM),
            polarity_dark=polarity,
            unit=MM,
        )

    if isinstance(primitive, gp.Arc):
        width = float(primitive.width)
        if width <= 0.0:
            return None
        nx1, ny1 = _rotate_point_cw(
            float(primitive.x1), float(primitive.y1), width_mm, height_mm, angle
        )
        nx2, ny2 = _rotate_point_cw(
            float(primitive.x2), float(primitive.y2), width_mm, height_mm, angle
        )
        ncx, ncy = _rotate_point_cw(
            float(primitive.cx), float(primitive.cy), width_mm, height_mm, angle
        )
        return go.Arc(
            x1=nx1,
            y1=ny1,
            x2=nx2,
            y2=ny2,
            cx=ncx - nx1,
            cy=ncy - ny1,
            clockwise=bool(primitive.clockwise),
            aperture=ap.CircleAperture(diameter=width, unit=MM),
            polarity_dark=polarity,
            unit=MM,
        )

    if isinstance(primitive, gp.ArcPoly):
        outline = [
            _rotate_point_cw(float(x), float(y), width_mm, height_mm, angle)
            for x, y in primitive.outline
        ]
        arc_centers = _rotate_arc_centers_cw(
            primitive.arc_centers, width_mm, height_mm, angle
        )
        return go.Region(
            outline=outline,
            arc_centers=arc_centers,
            polarity_dark=polarity,
            unit=MM,
        )

    raise GerberLoadError(
        f"неподдержанный примитив при повороте: {type(primitive).__name__}"
    )


def rotate_object_cw(
    obj: Any,
    width_mm: float,
    height_mm: float,
    angle_deg: int,
) -> list[Any]:
    """Повернуть один объект gerbonara по часовой стрелке на кратный 90° угол."""
    angle = _normalize_rotation(angle_deg)
    mm_obj = _to_mm(obj)
    if angle == 0:
        return [mm_obj]

    if isinstance(mm_obj, go.Line):
        if isinstance(mm_obj.aperture, (ap.ApertureMacroInstance, ap.PolygonAperture)):
            result = []
            for prim in mm_obj.to_primitives(unit=MM):
                converted = _rotate_primitive_cw(prim, width_mm, height_mm, angle)
                if converted is not None:
                    result.append(converted)
            return result
        nx1, ny1 = _rotate_point_cw(
            float(mm_obj.x1), float(mm_obj.y1), width_mm, height_mm, angle
        )
        nx2, ny2 = _rotate_point_cw(
            float(mm_obj.x2), float(mm_obj.y2), width_mm, height_mm, angle
        )
        return [
            go.Line(
                x1=nx1,
                y1=ny1,
                x2=nx2,
                y2=ny2,
                aperture=_rotate_aperture_cw(mm_obj.aperture, angle),
                polarity_dark=bool(mm_obj.polarity_dark),
                unit=MM,
            )
        ]

    if isinstance(mm_obj, go.Arc):
        nx1, ny1 = _rotate_point_cw(
            float(mm_obj.x1), float(mm_obj.y1), width_mm, height_mm, angle
        )
        nx2, ny2 = _rotate_point_cw(
            float(mm_obj.x2), float(mm_obj.y2), width_mm, height_mm, angle
        )
        ncx, ncy = _rotate_vector_cw(float(mm_obj.cx), float(mm_obj.cy), angle)
        return [
            go.Arc(
                x1=nx1,
                y1=ny1,
                x2=nx2,
                y2=ny2,
                cx=ncx,
                cy=ncy,
                clockwise=bool(mm_obj.clockwise),
                aperture=_rotate_aperture_cw(mm_obj.aperture, angle),
                polarity_dark=bool(mm_obj.polarity_dark),
                unit=MM,
            )
        ]

    if isinstance(mm_obj, go.Region):
        outline = [
            _rotate_point_cw(float(x), float(y), width_mm, height_mm, angle)
            for x, y in mm_obj.outline
        ]
        arc_centers = _rotate_arc_centers_cw(
            mm_obj.arc_centers, width_mm, height_mm, angle
        )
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
        if isinstance(
            aperture,
            (
                ap.CircleAperture,
                ap.RectangleAperture,
                ap.ObroundAperture,
                ap.PolygonAperture,
            ),
        ):
            nx, ny = _rotate_point_cw(
                float(mm_obj.x), float(mm_obj.y), width_mm, height_mm, angle
            )
            return [
                go.Flash(
                    x=nx,
                    y=ny,
                    aperture=_rotate_aperture_cw(aperture, angle),
                    polarity_dark=bool(mm_obj.polarity_dark),
                    unit=MM,
                )
            ]
        result = []
        for prim in mm_obj.to_primitives(unit=MM):
            converted = _rotate_primitive_cw(prim, width_mm, height_mm, angle)
            if converted is not None:
                result.append(converted)
        return result

    raise GerberLoadError(f"неподдержанный объект при повороте: {type(mm_obj).__name__}")


def transform_cell_drill(
    drill: DrillSource,
    *,
    ref_origin_x_mm: float,
    ref_origin_y_mm: float,
    ref_width_mm: float = 0.0,
    ref_height_mm: float = 0.0,
    rotation_deg: int = 0,
    offset_x_mm: float,
    offset_y_mm: float,
) -> tuple[list[DrillHole], list[DrillSlot]]:
    """Перевести отверстия и пазы одной ячейки в координаты панели (вид сверху)."""
    angle = _normalize_rotation(rotation_deg)
    out_holes: list[DrillHole] = []
    for h in drill.holes:
        rx, ry = _rotate_point_cw(
            h.x_mm - ref_origin_x_mm,
            h.y_mm - ref_origin_y_mm,
            ref_width_mm,
            ref_height_mm,
            angle,
        )
        out_holes.append(
            DrillHole(
                x_mm=rx + offset_x_mm,
                y_mm=ry + offset_y_mm,
                diameter_mm=h.diameter_mm,
            )
        )
    out_slots: list[DrillSlot] = []
    for s in drill.slots:
        rx1, ry1 = _rotate_point_cw(
            s.x1_mm - ref_origin_x_mm,
            s.y1_mm - ref_origin_y_mm,
            ref_width_mm,
            ref_height_mm,
            angle,
        )
        rx2, ry2 = _rotate_point_cw(
            s.x2_mm - ref_origin_x_mm,
            s.y2_mm - ref_origin_y_mm,
            ref_width_mm,
            ref_height_mm,
            angle,
        )
        out_slots.append(
            DrillSlot(
                x1_mm=rx1 + offset_x_mm,
                y1_mm=ry1 + offset_y_mm,
                x2_mm=rx2 + offset_x_mm,
                y2_mm=ry2 + offset_y_mm,
                diameter_mm=s.diameter_mm,
            )
        )
    return out_holes, out_slots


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
    ref_origin_x_mm: float,
    ref_origin_y_mm: float,
    ref_width_mm: float,
    ref_height_mm: float,
    negative: bool,
    rotation_deg: int = 0,
    offset_x_mm: float,
    offset_y_mm: float,
    objects: Sequence[Any] | None = None,
) -> list[Any]:
    """Подготовить объекты одного слоя ячейки в единой опорной рамке панели."""
    angle = _normalize_rotation(rotation_deg)
    shift_x = source.origin_x_mm - ref_origin_x_mm
    shift_y = source.origin_y_mm - ref_origin_y_mm

    src_objects = source.gerber.objects if objects is None else objects
    out_objects: list[Any] = []
    for obj in src_objects:
        copied = _to_mm(obj)
        if shift_x != 0.0 or shift_y != 0.0:
            copied.offset(shift_x, shift_y, unit=MM)
        out_objects.append(copied)

    if negative:
        for obj in out_objects:
            obj.polarity_dark = not bool(obj.polarity_dark)

        background = go.Region.from_rectangle(
            0.0,
            0.0,
            ref_width_mm,
            ref_height_mm,
            unit=MM,
        )
        background.polarity_dark = True
        out_objects.insert(0, background)

    if angle != 0:
        rotated: list[Any] = []
        for obj in out_objects:
            rotated.extend(rotate_object_cw(obj, ref_width_mm, ref_height_mm, angle))
        out_objects = rotated

    if offset_x_mm != 0.0 or offset_y_mm != 0.0:
        for obj in out_objects:
            obj.offset(offset_x_mm, offset_y_mm, unit=MM)

    return out_objects


def _inject_x2_header(raw_text: str, layer_id: LayerId, *, negative: bool) -> str:
    meta = LAYER_META[layer_id]
    polarity = "Negative" if negative else "Positive"
    x2_lines = [
        f"%TF.FileFunction,{meta.x2_function}*%",
        f"%TF.FilePolarity,{polarity}*%",
    ]
    out: list[str] = []
    inserted = False
    for line in raw_text.splitlines():
        if line.startswith(("%TF.FileFunction", "%TF.FilePolarity", "%TF.MD5")):
            continue
        if not inserted and line == "%MOMM*%":
            out.extend(x2_lines)
            inserted = True
        out.append("G75*" if line == "G75" else line)
    if not inserted:
        out = [*x2_lines, *out]
    return "\n".join(out) + "\n"


def export_panel_gerber(
    placements: Iterable[Any],
    output_path: Path | str | None = None,
    *,
    layer_id: LayerId,
    negative: bool = False,
    mirror_x: bool = False,
    panel_width_mm: float = 0.0,
    fiducials: Sequence[tuple[float, float]] = (),
    fiducial_diameter_mm: float = FIDUCIAL_DIAMETER_MM,
    normalize_hatch: bool = False,
) -> GerberFile:
    """Собрать плоский RS-274X Gerber для одного слоя панели с X2-атрибутами."""
    all_objects: list[Any] = []
    normalized_cache: dict[int, list[Any]] = {}
    for placement in placements:
        cell = placement.cell
        source = cell.layer(layer_id)
        if source is None:
            continue
        source_objs: Sequence[Any] | None = None
        if normalize_hatch:
            cache_key = id(source)
            cached = normalized_cache.get(cache_key)
            if cached is None:
                cached, _ = normalize_gerber_objects(source.gerber.objects)
                normalized_cache[cache_key] = cached
            source_objs = cached
        all_objects.extend(
            transform_cell_objects(
                source,
                ref_origin_x_mm=cell.origin_x_mm,
                ref_origin_y_mm=cell.origin_y_mm,
                ref_width_mm=cell.raw_width_mm,
                ref_height_mm=cell.raw_height_mm,
                negative=negative,
                rotation_deg=cell.rotation_deg,
                offset_x_mm=placement.content_x_mm,
                offset_y_mm=placement.content_y_mm,
                objects=source_objs,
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

    if mirror_x:
        if panel_width_mm <= 0.0:
            raise ValueError("для зеркалирования панели требуется положительная ширина")
        mirrored: list[Any] = []
        for obj in all_objects:
            mirrored.extend(mirror_object_x(obj, panel_width_mm))
        all_objects = mirrored

    panel = GerberFile(objects=all_objects, import_settings=None)
    panel.dedup_apertures(EXPORT_SETTINGS)

    if output_path is not None:
        dest = Path(output_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        raw = panel.write_to_bytes(settings=EXPORT_SETTINGS, drop_comments=True).decode("utf-8")
        # В gerbonara 1.6.3 'G75' пишется без '*', плюс пишем корректные X2-атрибуты слоя.
        dest.write_text(
            _inject_x2_header(raw, layer_id, negative=negative),
            encoding="utf-8",
        )

    return panel


def _make_rect_outline_objects(
    x0_mm: float,
    y0_mm: float,
    width_mm: float,
    height_mm: float,
    line_width_mm: float = 0.1,
) -> list[go.Line]:
    x1_mm = x0_mm + width_mm
    y1_mm = y0_mm + height_mm
    aperture = ap.CircleAperture(diameter=line_width_mm, unit=MM)
    corners = (
        (x0_mm, y0_mm),
        (x1_mm, y0_mm),
        (x1_mm, y1_mm),
        (x0_mm, y1_mm),
    )
    return [
        go.Line(
            x1=corners[i][0],
            y1=corners[i][1],
            x2=corners[(i + 1) % 4][0],
            y2=corners[(i + 1) % 4][1],
            aperture=copy.deepcopy(aperture),
            polarity_dark=True,
            unit=MM,
        )
        for i in range(4)
    ]


def export_panel_profile_gerber(
    placements: Iterable[Any],
    output_path: Path | str | None = None,
) -> GerberFile:
    """Собрать RS-274X контур обрезки панели (без реперов, позитив, вид сверху)."""
    all_objects: list[Any] = []
    for placement in placements:
        cell = placement.cell
        if cell.is_empty:
            continue
        profile_src = cell.layer(LayerId.PROFILE)
        if profile_src is not None:
            all_objects.extend(
                transform_cell_objects(
                    profile_src,
                    ref_origin_x_mm=cell.origin_x_mm,
                    ref_origin_y_mm=cell.origin_y_mm,
                    ref_width_mm=cell.raw_width_mm,
                    ref_height_mm=cell.raw_height_mm,
                    negative=False,
                    rotation_deg=cell.rotation_deg,
                    offset_x_mm=placement.content_x_mm,
                    offset_y_mm=placement.content_y_mm,
                )
            )
        elif placement.content_w_mm > 0.0 and placement.content_h_mm > 0.0:
            all_objects.extend(
                _make_rect_outline_objects(
                    placement.content_x_mm,
                    placement.content_y_mm,
                    placement.content_w_mm,
                    placement.content_h_mm,
                )
            )

    panel = GerberFile(objects=all_objects, import_settings=None)
    panel.dedup_apertures(EXPORT_SETTINGS)

    if output_path is not None:
        dest = Path(output_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        raw = panel.write_to_bytes(settings=EXPORT_SETTINGS, drop_comments=True).decode("utf-8")
        dest.write_text(
            _inject_x2_header(raw, LayerId.PROFILE, negative=False),
            encoding="utf-8",
        )

    return panel


def write_panel_excellon(
    holes: Sequence[DrillHole],
    output_path: Path | str,
) -> Path:
    """Записать Excellon-файл круглых отверстий (без пазов) в мм с точками."""
    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)

    by_tool: dict[float, list[str]] = {}
    for hole in holes:
        key = round(float(hole.diameter_mm), 4)
        by_tool.setdefault(key, []).append(f"X{hole.x_mm:.4f}Y{hole.y_mm:.4f}")

    sorted_diams = sorted(by_tool)
    lines = [
        "M48",
        ";Panelizer drill export",
        "FMAT,2",
        "METRIC,TZ",
        "G90",
    ]
    for idx, diam in enumerate(sorted_diams, start=1):
        lines.append(f"T{idx:02d}C{diam:.3f}")
    lines.extend(["%", "G05"])
    for idx, diam in enumerate(sorted_diams, start=1):
        lines.append(f"T{idx:02d}")
        lines.extend(by_tool[diam])
    lines.extend(["T00", "M30"])
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return dest


def write_panel_slots_excellon(
    slots: Sequence[DrillSlot],
    output_path: Path | str,
) -> Path:
    """Записать Excellon-файл слотов (G00/M15/G01/M16) в мм с точками."""
    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)

    by_tool: dict[float, list[DrillSlot]] = {}
    for slot in slots:
        key = round(float(slot.diameter_mm), 4)
        by_tool.setdefault(key, []).append(slot)

    sorted_diams = sorted(by_tool)
    lines = [
        "M48",
        ";Panelizer slots export",
        "FMAT,2",
        "METRIC,TZ",
        "G90",
    ]
    for idx, diam in enumerate(sorted_diams, start=1):
        lines.append(f"T{idx:02d}C{diam:.3f}")
    lines.extend(["%", "G05"])
    for idx, diam in enumerate(sorted_diams, start=1):
        lines.append(f"T{idx:02d}")
        for slot in by_tool[diam]:
            lines.append(f"G00X{slot.x1_mm:.4f}Y{slot.y1_mm:.4f}")
            lines.append("M15")
            lines.append(f"G01X{slot.x2_mm:.4f}Y{slot.y2_mm:.4f}")
            lines.append("M16")
    lines.extend(["M17", "T00", "M30"])
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return dest


def write_fiducials_excellon(
    fiducials: Sequence[tuple[float, float]],
    output_path: Path | str,
    *,
    diameter_mm: float = FIDUCIAL_DIAMETER_MM,
) -> Path:
    """Записать Excellon-файл реперных отверстий в мм с явными десятичными точками."""
    holes = [
        DrillHole(x_mm=float(fx), y_mm=float(fy), diameter_mm=diameter_mm)
        for fx, fy in fiducials
    ]
    return write_panel_excellon(holes, output_path)
