"""Тесты скрипта сборки build.py (без запуска Nuitka)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import build
from version import VERSION


def test_windows_version_padding_and_validation() -> None:
    assert build.windows_version("0.3") == "0.3.0.0"
    assert build.windows_version("1.2.3") == "1.2.3.0"
    with pytest.raises(ValueError):
        build.windows_version("v0.3")
    with pytest.raises(ValueError):
        build.windows_version("1.2.3.4.5")


def test_command_includes_certifi_and_test_flavor() -> None:
    prod_cmd = build.command(test=False)
    assert "--include-package-data=certifi" in prod_cmd
    assert f"--include-module={build.FLAVOR_MODULE}" not in prod_cmd

    test_cmd = build.command(test=True)
    assert "--include-package-data=certifi" in test_cmd
    assert f"--include-module={build.FLAVOR_MODULE}" in test_cmd


def test_write_manifest_and_manifest_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert build.manifest(["--manifest"], output=tmp_path) == 1
    capsys.readouterr()

    exe = tmp_path / build.OUTPUT_FILENAME
    payload = b"MZfake-exe-content"
    exe.write_bytes(payload)

    rc = build.manifest(["--manifest", "Релиз 0.3"], output=tmp_path)
    assert rc == 0
    lines = [line.strip() for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert lines == [str(exe), str(tmp_path / build.MANIFEST_NAME)]

    data = json.loads((tmp_path / build.MANIFEST_NAME).read_text(encoding="utf-8"))
    assert data["version"] == VERSION
    assert data["sha256"] == hashlib.sha256(payload).hexdigest()
    assert data["notes"] == "Релиз 0.3"


def test_build_rejects_unknown_flags() -> None:
    assert build.build(["--unknown"]) == 2
