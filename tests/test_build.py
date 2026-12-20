"""Тесты скрипта сборки Nuitka (без запуска самой компиляции)."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

import build
from version import VERSION


def test_windows_version_padding() -> None:
    assert build.windows_version("0.1") == "0.1.0.0"
    assert build.windows_version("1.2.3") == "1.2.3.0"
    assert build.windows_version("1.2.3.4") == "1.2.3.4"
    with pytest.raises(ValueError):
        build.windows_version("0.1-beta")


def test_command_contains_required_flags() -> None:
    cmd = build.command()
    expected_ver = build.windows_version(VERSION)
    assert "--onefile" in cmd
    assert "--enable-plugin=pyside6" in cmd
    assert "--windows-console-mode=disable" in cmd
    assert "--windows-icon-from-ico=icon.ico" in cmd
    assert "--include-data-files=icon.ico=icon.ico" in cmd
    assert f"--file-version={expected_ver}" in cmd
    assert f"--product-version={expected_ver}" in cmd
    assert "--clean-cache=ccache" in cmd
    assert "--output-filename=Panelizer.exe" in cmd
    assert cmd[-1] == "main.py"


def test_ensure_icon_generates_ico(tmp_path: Path) -> None:
    png = tmp_path / "icon.png"
    ico = tmp_path / "icon.ico"
    Image.new("RGBA", (64, 64), (20, 120, 220, 255)).save(png)
    result = build.ensure_icon(png, ico)
    assert result == ico
    assert ico.exists()
    with Image.open(ico) as img:
        assert img.format == "ICO"
