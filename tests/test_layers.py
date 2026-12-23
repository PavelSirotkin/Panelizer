"""Тесты автоопределения слоёв (X2 -> %LN -> расширение -> имя)."""

from __future__ import annotations

from pathlib import Path

import pytest

from panelizer.layers import (
    ALL_LAYERS,
    LAYER_META,
    LayerId,
    detect_gerber_layer,
    detect_import_target,
)

ROOT = Path(__file__).resolve().parent.parent
MULTI = ROOT / "samples" / "Multi"


def test_all_seven_layers_have_unique_metadata() -> None:
    assert len(ALL_LAYERS) == 7
    assert len({LAYER_META[lid].file_suffix for lid in ALL_LAYERS}) == 7
    assert len({LAYER_META[lid].x2_function for lid in ALL_LAYERS}) == 7


@pytest.mark.parametrize(
    ("filename", "expected_target"),
    [
        ("Carriage_LAS_DRV_NOflip_LasPointer-RoundHoles.TXT", "drill"),
        ("Carriage_LAS_DRV_NOflip_LasPointer_Copper_Signal_Bot.gbr", LayerId.COPPER_BOT),
        ("Carriage_LAS_DRV_NOflip_LasPointer_Copper_Signal_Top.gbr", LayerId.COPPER_TOP),
        ("Carriage_LAS_DRV_NOflip_LasPointer_Soldermask_Bot.gbr", LayerId.MASK_BOT),
        ("Carriage_LAS_DRV_NOflip_LasPointer_Soldermask_Top.gbr", LayerId.MASK_TOP),
        ("HLDI_G431RxT6_CH334R_EXT_Ldrw-RoundHoles.TXT", "drill"),
        ("HLDI_G431RxT6_CH334R_EXT_Ldrw_Copper_Signal_Bot.gbr", LayerId.COPPER_BOT),
        ("HLDI_G431RxT6_CH334R_EXT_Ldrw_Copper_Signal_Top.gbr", LayerId.COPPER_TOP),
        ("HLDI_G431RxT6_CH334R_EXT_Ldrw_Soldermask_Bot.gbr", LayerId.MASK_BOT),
        ("HLDI_G431RxT6_CH334R_EXT_Ldrw_Soldermask_Top.gbr", LayerId.MASK_TOP),
        ("Motor_driver.TXT", "drill"),
        ("Motor_driver_Copper_Signal_Bot.gbr", LayerId.COPPER_BOT),
        ("Motor_driver_Copper_Signal_Top.gbr", LayerId.COPPER_TOP),
        ("Motor_driver_Soldermask_Bot.gbr", LayerId.MASK_BOT),
        ("Motor_driver_Soldermask_Top.gbr", LayerId.MASK_TOP),
    ],
)
def test_detect_import_target_on_multi_samples(filename: str, expected_target: object) -> None:
    det = detect_import_target(MULTI / filename)
    assert det.target == expected_target


def test_detect_gerber_layer_x2_and_comments_and_extensions() -> None:
    x2_text = "%TF.FileFunction,Legend,Bot*%\n%FSLAX46Y46*%\n%MOMM*%\nM02*\n"
    d_x2 = detect_gerber_layer("unknown.gbr", x2_text)
    assert d_x2.target == LayerId.SILK_BOT
    assert d_x2.source == "x2"
    assert d_x2.confident is True

    cmt_text = "G04 #@! TF.FileFunction,Soldermask,Top*\n%FSLAX46Y46*%\n%MOMM*%\nM02*\n"
    d_cmt = detect_gerber_layer("foo.gbr", cmt_text)
    assert d_cmt.target == LayerId.MASK_TOP
    assert d_cmt.source == "x2"

    ln_text = "%LNTopSilk*%\n%FSLAX46Y46*%\n%MOMM*%\nM02*\n"
    d_ln = detect_gerber_layer("bar.gbr", ln_text)
    assert d_ln.target == LayerId.SILK_TOP
    assert d_ln.source == "layer_name"
    assert d_ln.confident is True

    d_ext = detect_gerber_layer("board.gto", "%FSLAX46Y46*%\n%MOMM*%\nM02*\n")
    assert d_ext.target == LayerId.SILK_TOP
    assert d_ext.source == "extension"
    assert d_ext.confident is True

    d_ru = detect_gerber_layer("маска_низ.gbr", "%FSLAX46Y46*%\n%MOMM*%\nM02*\n")
    assert d_ru.target == LayerId.MASK_BOT
    assert d_ru.source == "filename"

    d_paste = detect_gerber_layer("TopPaste.gbr", "%FSLAX46Y46*%\n%MOMM*%\nM02*\n")
    assert d_paste.target == "skip"
    assert d_paste.source == "unsupported"
    assert d_paste.confident is True

    d_unknown = detect_gerber_layer("1 - Верхний.gbr", "%FSLAX46Y46*%\n%MOMM*%\nM02*\n")
    assert d_unknown.target == "skip"
    assert d_unknown.source == ""
    assert d_unknown.confident is False

    d_x2_profile = detect_gerber_layer(
        "board.gbr", "%TF.FileFunction,Profile,NP*%\n%FSLAX46Y46*%\n%MOMM*%\nM02*\n"
    )
    assert d_x2_profile.target == LayerId.PROFILE
    assert d_x2_profile.source == "x2"
    assert d_x2_profile.confident is True

    d_x2_other = detect_gerber_layer(
        "board.gbr", "%TF.FileFunction,Paste,Top*%\n%FSLAX46Y46*%\n%MOMM*%\nM02*\n"
    )
    assert d_x2_other.target == "skip"
    assert d_x2_other.source == "unsupported"


@pytest.mark.parametrize(
    ("filename", "expected_target"),
    [
        ("Материнка универсальная_Profile.gbr", LayerId.PROFILE),
        ("simplified_periphery_board-Edge_Cuts.gbr", LayerId.PROFILE),
        ("board.gm1", LayerId.PROFILE),
        ("board.gko", LayerId.PROFILE),
        ("board.gml", LayerId.PROFILE),
        ("Mechanical_1.gbr", LayerId.PROFILE),
        ("контур.gbr", LayerId.PROFILE),
        ("Mechanical2.gbr", "skip"),
    ],
)
def test_detect_profile_layer_variants(filename: str, expected_target: object) -> None:
    det = detect_gerber_layer(filename, "%FSLAX46Y46*%\n%MOMM*%\nM02*\n")
    assert det.target == expected_target
