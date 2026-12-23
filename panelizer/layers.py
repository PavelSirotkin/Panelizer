"""Описание слоёв панели и 4-ступенчатое автоопределение (X2 → %LN → расширение → имя)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal

__all__ = [
    "ALL_LAYERS",
    "LAYER_META",
    "SOURCE_LABELS",
    "DetectedFile",
    "ImportTarget",
    "LayerId",
    "LayerMeta",
    "detect_gerber_layer",
    "detect_import_target",
]


class LayerId(StrEnum):
    """Поддерживаемые слои Gerber в порядке показа в интерфейсе."""

    COPPER_TOP = "copper_top"
    COPPER_BOT = "copper_bot"
    MASK_TOP = "mask_top"
    MASK_BOT = "mask_bot"
    SILK_TOP = "silk_top"
    SILK_BOT = "silk_bot"
    PROFILE = "profile"


ImportTarget = LayerId | Literal["drill", "skip"]


@dataclass(frozen=True, slots=True)
class LayerMeta:
    """Метаданные одного слоя панели."""

    layer_id: LayerId
    label: str
    short_label: str
    file_suffix: str
    x2_function: str
    color_hex: str
    is_bottom: bool
    is_mask: bool
    is_profile: bool = False


ALL_LAYERS: tuple[LayerId, ...] = (
    LayerId.COPPER_TOP,
    LayerId.COPPER_BOT,
    LayerId.MASK_TOP,
    LayerId.MASK_BOT,
    LayerId.SILK_TOP,
    LayerId.SILK_BOT,
    LayerId.PROFILE,
)

LAYER_META: dict[LayerId, LayerMeta] = {
    LayerId.COPPER_TOP: LayerMeta(
        layer_id=LayerId.COPPER_TOP,
        label="Медь верх",
        short_label="Медь В",
        file_suffix="copper_top",
        x2_function="Copper,L1,Top,Signal",
        color_hex="#d9a441",
        is_bottom=False,
        is_mask=False,
    ),
    LayerId.COPPER_BOT: LayerMeta(
        layer_id=LayerId.COPPER_BOT,
        label="Медь низ",
        short_label="Медь Н",
        file_suffix="copper_bot",
        x2_function="Copper,L2,Bot,Signal",
        color_hex="#d9a441",
        is_bottom=True,
        is_mask=False,
    ),
    LayerId.MASK_TOP: LayerMeta(
        layer_id=LayerId.MASK_TOP,
        label="Маска верх",
        short_label="Маска В",
        file_suffix="mask_top",
        x2_function="Soldermask,Top",
        color_hex="#2ea043",
        is_bottom=False,
        is_mask=True,
    ),
    LayerId.MASK_BOT: LayerMeta(
        layer_id=LayerId.MASK_BOT,
        label="Маска низ",
        short_label="Маска Н",
        file_suffix="mask_bot",
        x2_function="Soldermask,Bot",
        color_hex="#2ea043",
        is_bottom=True,
        is_mask=True,
    ),
    LayerId.SILK_TOP: LayerMeta(
        layer_id=LayerId.SILK_TOP,
        label="Шёлк верх",
        short_label="Шёлк В",
        file_suffix="silk_top",
        x2_function="Legend,Top",
        color_hex="#dce3ec",
        is_bottom=False,
        is_mask=False,
    ),
    LayerId.SILK_BOT: LayerMeta(
        layer_id=LayerId.SILK_BOT,
        label="Шёлк низ",
        short_label="Шёлк Н",
        file_suffix="silk_bot",
        x2_function="Legend,Bot",
        color_hex="#dce3ec",
        is_bottom=True,
        is_mask=False,
    ),
    LayerId.PROFILE: LayerMeta(
        layer_id=LayerId.PROFILE,
        label="Контур",
        short_label="Контур",
        file_suffix="profile",
        x2_function="Profile,NP",
        color_hex="#38bdf8",
        is_bottom=False,
        is_mask=False,
        is_profile=True,
    ),
}

SOURCE_LABELS: dict[str, str] = {
    "x2": "X2",
    "layer_name": "%LN",
    "extension": "расширение",
    "filename": "имя файла",
    "excellon": "Excellon",
    "unsupported": "не поддерживается",
    "": "не опознан",
}


@dataclass(frozen=True, slots=True)
class DetectedFile:
    """Результат автоопределения роли выбранного файла."""

    path: Path
    target: ImportTarget
    source: str
    confident: bool


# --- Константы распознавания (по образцу ALIS/PC/alis/gerber/function.py) ---

_COPPER = "copper"
_MASK = "soldermask"
_LEGEND = "legend"
_PROFILE = "profile"
_TOP = "top"
_BOTTOM = "bottom"

_KIND_SIDE_TO_LAYER: dict[tuple[str, str], LayerId] = {
    (_COPPER, _TOP): LayerId.COPPER_TOP,
    (_COPPER, _BOTTOM): LayerId.COPPER_BOT,
    (_MASK, _TOP): LayerId.MASK_TOP,
    (_MASK, _BOTTOM): LayerId.MASK_BOT,
    (_LEGEND, _TOP): LayerId.SILK_TOP,
    (_LEGEND, _BOTTOM): LayerId.SILK_BOT,
}

_X2_ATTR_RE = re.compile(
    r"(?im)^\s*(?:%TF\.|G04\s+#@!\s*TF\.)(FileFunction)\s*,\s*([^*\r\n]*)\*"
)
_LN_RE = re.compile(r"(?im)%LN\s*([^%*\r\n]+?)\s*\*")
_ALNUM_RUN_RE = re.compile(r"[^\W_]+")
_CAMEL_RE = re.compile(
    r"(?<=[a-zа-яё0-9])(?=[A-ZА-ЯЁ])|(?<=[A-ZА-ЯЁ])(?=[A-ZА-ЯЁ][a-zа-яё])"
)

_EXT_MAP: dict[str, tuple[str, str]] = {
    ".gtl": (_COPPER, _TOP),
    ".gbl": (_COPPER, _BOTTOM),
    ".gts": (_MASK, _TOP),
    ".gbs": (_MASK, _BOTTOM),
    ".gto": (_LEGEND, _TOP),
    ".gbo": (_LEGEND, _BOTTOM),
    ".cmp": (_COPPER, _TOP),
    ".sol": (_COPPER, _BOTTOM),
    ".stc": (_MASK, _TOP),
    ".sts": (_MASK, _BOTTOM),
    ".plc": (_LEGEND, _TOP),
    ".pls": (_LEGEND, _BOTTOM),
    ".gm1": (_PROFILE, ""),
    ".gko": (_PROFILE, ""),
    ".gml": (_PROFILE, ""),
}

_SIDE_WORDS: dict[str, str] = {
    "top": _TOP,
    "t": _TOP,
    "bot": _BOTTOM,
    "bottom": _BOTTOM,
    "b": _BOTTOM,
}

_KIND_WORDS: dict[str, str] = {
    "copper": _COPPER,
    "soldermask": _MASK,
    "legend": _LEGEND,
    "profile": _PROFILE,
    "outline": _PROFILE,
}

_PROFILE_TOKENS = frozenset(
    {
        "profile",
        "outline",
        "edgecuts",
        "boardoutline",
        "keepout",
        "mechanical1",
        "mech1",
        "gm1",
        "gko",
        "gml",
        "контур",
    }
)
_PROFILE_PAIRS = frozenset(
    {
        ("edge", "cuts"),
        ("board", "outline"),
        ("mechanical", "1"),
        ("mech", "1"),
    }
)

_COPPER_TOKENS = frozenset({"copper", "cu", "signal", "медь"})
_MASK_TOKENS = frozenset({"mask", "soldermask", "solderstop", "маска"})
_LEGEND_TOKENS = frozenset(
    {
        "silk",
        "silks",
        "silkscreen",
        "legend",
        "overlay",
        "шелкография",
        "шелк",
        "шёлк",
        "маркировка",
    }
)
_LAYER_TYPE_WORDS = _COPPER_TOKENS | _MASK_TOKENS | _LEGEND_TOKENS
_UNSUPPORTED_TOKENS = frozenset(
    {
        "paste",
        "pastemask",
        "solderpaste",
        "stencil",
        "паста",
        "assembly",
        "dimension",
        "mechanical",
        "drilldrawing",
    }
)

_TOP_TOKENS = frozenset({"top", "front", "cmp", "верх", "верхний", "верхняя"})
_BOTTOM_TOKENS = frozenset(
    {"bot", "bott", "bottom", "back", "sld", "низ", "нижний", "нижняя"}
)

_COMPOUND_TOKENS: dict[str, tuple[str, str]] = {
    "toplayer": (_COPPER, _TOP),
    "botlayer": (_COPPER, _BOTTOM),
    "bottomlayer": (_COPPER, _BOTTOM),
    "tstop": (_MASK, _TOP),
    "bstop": (_MASK, _BOTTOM),
    "topmask": (_MASK, _TOP),
    "botmask": (_MASK, _BOTTOM),
    "bottommask": (_MASK, _BOTTOM),
    "tmask": (_MASK, _TOP),
    "bmask": (_MASK, _BOTTOM),
    "tsm": (_MASK, _TOP),
    "bsm": (_MASK, _BOTTOM),
    "topsilk": (_LEGEND, _TOP),
    "botsilk": (_LEGEND, _BOTTOM),
    "bottomsilk": (_LEGEND, _BOTTOM),
    "tsilk": (_LEGEND, _TOP),
    "bsilk": (_LEGEND, _BOTTOM),
    "tplace": (_LEGEND, _TOP),
    "bplace": (_LEGEND, _BOTTOM),
    "topoverlay": (_LEGEND, _TOP),
    "botoverlay": (_LEGEND, _BOTTOM),
    "bottomoverlay": (_LEGEND, _BOTTOM),
}


def _tokenize(raw: str) -> list[str]:
    tokens: list[str] = []
    for run in _ALNUM_RUN_RE.findall(raw):
        for piece in _CAMEL_RE.split(run):
            if piece:
                tokens.append(piece.lower())
    return tokens


def _parse_x2_file_function(text: str) -> tuple[str, str, bool]:
    """Вернуть (kind, side, found_x2_function)."""
    match = _X2_ATTR_RE.search(text)
    if match is None:
        return "", "", False
    fields = [part.strip() for part in match.group(2).split(",") if part.strip()]
    if not fields:
        return "", "", False
    raw_kind = fields[0].lower()
    kind = _KIND_WORDS.get(raw_kind, raw_kind)
    side = ""
    for val in fields[1:]:
        found = _SIDE_WORDS.get(val.lower())
        if found is not None:
            side = found
            break
    return kind, side, True


def _infer_from_tokens(tokens: list[str]) -> tuple[str, str, bool]:
    """Вернуть (kind, side, is_unsupported)."""
    if any(tok in _PROFILE_TOKENS for tok in tokens):
        return _PROFILE, "", False
    if any(
        (tokens[idx], tokens[idx + 1]) in _PROFILE_PAIRS
        for idx in range(len(tokens) - 1)
    ):
        return _PROFILE, "", False
    if any(tok in _UNSUPPORTED_TOKENS for tok in tokens):
        return "", "", True

    kinds: set[str] = set()
    sides: set[str] = set()

    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        compound = _COMPOUND_TOKENS.get(tok)
        if compound is not None:
            kinds.add(compound[0])
            sides.add(compound[1])
            idx += 1
            continue

        if idx + 1 < len(tokens):
            pair = _COMPOUND_TOKENS.get(f"{tok}{tokens[idx + 1]}")
            if pair is not None:
                kinds.add(pair[0])
                sides.add(pair[1])
                idx += 2
                continue

        if tok in _COPPER_TOKENS:
            kinds.add(_COPPER)
        elif tok in _MASK_TOKENS:
            kinds.add(_MASK)
        elif tok in _LEGEND_TOKENS:
            kinds.add(_LEGEND)

        if tok in _TOP_TOKENS:
            sides.add(_TOP)
        elif tok in _BOTTOM_TOKENS:
            sides.add(_BOTTOM)
        elif idx + 1 < len(tokens) and tokens[idx + 1] in _LAYER_TYPE_WORDS:
            if tok in ("f", "t"):
                sides.add(_TOP)
            elif tok == "b":
                sides.add(_BOTTOM)
        idx += 1

    kind = next(iter(kinds)) if len(kinds) == 1 else ""
    side = next(iter(sides)) if len(sides) == 1 else ""
    return kind, side, False


def _pick_best(candidates: list[tuple[str, str, str]]) -> tuple[str, str, str]:
    if not candidates:
        return "", "", ""
    kind, side, source = candidates[0]
    for next_kind, next_side, next_source in candidates[1:]:
        if kind and side:
            break
        if next_kind and kind and next_kind != kind:
            continue
        if next_side and side and next_side != side:
            continue
        if not kind and next_kind:
            kind = next_kind
            source = next_source
        if not side and next_side:
            side = next_side
            if source == candidates[0][2] and not candidates[0][0]:
                source = next_source
    return kind, side, source


def detect_gerber_layer(path: Path | str, text: str) -> DetectedFile:
    """Определить один из 6 поддерживаемых слоёв Gerber (или skip)."""
    file_path = Path(path)

    x2_kind, x2_side, has_x2 = _parse_x2_file_function(text)
    if has_x2:
        if x2_kind == _PROFILE:
            return DetectedFile(
                path=file_path, target=LayerId.PROFILE, source="x2", confident=True
            )
        layer = _KIND_SIDE_TO_LAYER.get((x2_kind, x2_side))
        if layer is not None:
            return DetectedFile(path=file_path, target=layer, source="x2", confident=True)
        if x2_kind and x2_kind not in _KIND_WORDS:
            return DetectedFile(
                path=file_path, target="skip", source="unsupported", confident=True
            )

    candidates: list[tuple[str, str, str]] = []
    ln_tokens: list[str] = []
    for match in _LN_RE.finditer(text):
        ln_tokens.extend(_tokenize(match.group(1)))
    if ln_tokens:
        ln_kind, ln_side, ln_unsupported = _infer_from_tokens(ln_tokens)
        if ln_unsupported:
            return DetectedFile(
                path=file_path, target="skip", source="unsupported", confident=True
            )
        if ln_kind or ln_side:
            candidates.append((ln_kind, ln_side, "layer_name"))

    ext_pair = _EXT_MAP.get(file_path.suffix.lower())
    if ext_pair is not None:
        candidates.append((ext_pair[0], ext_pair[1], "extension"))

    name_kind, name_side, name_unsupported = _infer_from_tokens(_tokenize(file_path.stem))
    if name_unsupported:
        return DetectedFile(
            path=file_path, target="skip", source="unsupported", confident=True
        )
    if name_kind or name_side:
        candidates.append((name_kind, name_side, "filename"))

    kind, side, source = _pick_best(candidates)
    if kind == _PROFILE:
        confident = source in ("layer_name", "extension")
        return DetectedFile(
            path=file_path, target=LayerId.PROFILE, source=source, confident=confident
        )
    layer = _KIND_SIDE_TO_LAYER.get((kind, side))
    if layer is not None:
        confident = source in ("layer_name", "extension")
        return DetectedFile(path=file_path, target=layer, source=source, confident=confident)

    return DetectedFile(path=file_path, target="skip", source="", confident=False)


def detect_import_target(path: Path | str, text: str | None = None) -> DetectedFile:
    """Определить назначение файла (6 слоёв Gerber, сверловка Excellon или skip)."""
    from .gerber_io import detect_file_kind, read_gerber_text

    file_path = Path(path)
    content = text if text is not None else read_gerber_text(file_path)
    if detect_file_kind(file_path, content) == "excellon":
        return DetectedFile(
            path=file_path,
            target="drill",
            source="excellon",
            confident=True,
        )
    return detect_gerber_layer(file_path, content)
