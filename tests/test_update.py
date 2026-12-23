"""Тесты модуля автообновления panelizer.update (без сети)."""

from __future__ import annotations

import hashlib
import io
import json
import types
from pathlib import Path
from typing import Any

import pytest

from panelizer.update import (
    DIR_VARIABLE,
    EXE_NAME,
    EXE_VARIABLE,
    NEW_EXE_NAME,
    OLD_EXE_NAME,
    UpdateError,
    UpdateInfo,
    check,
    download,
    is_newer,
    latest_url,
    manifest_json,
    parse_version,
    replace_script,
    start_replacement,
)


class _FakeResponse(io.BytesIO):
    def __init__(self, payload: bytes, headers: dict[str, str] | None = None) -> None:
        super().__init__(payload)
        self.headers = headers if headers is not None else {"Content-Length": str(len(payload))}

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


def test_parse_version_and_is_newer() -> None:
    assert parse_version("0.3") == (0, 3, 0)
    assert parse_version("0.3.0") == (0, 3, 0)
    assert parse_version(" 1.2.4 ") == (1, 2, 4)
    assert parse_version("v1.2") is None
    assert parse_version("1") is None
    assert parse_version("1.2.3.4") is None
    assert parse_version("1.x") is None

    assert is_newer("0.4", "0.3") is True
    assert is_newer("0.3.1", "0.3") is True
    assert is_newer("0.3.0", "0.3") is False
    assert is_newer("0.2", "0.3") is False
    assert is_newer("bad", "0.3") is False
    assert is_newer("1.0", "bad") is False


def test_manifest_json_validates_and_formats() -> None:
    digest = "a" * 64
    raw = manifest_json("0.3", digest, "Новый слой")
    data = json.loads(raw)
    assert data == {"version": "0.3", "sha256": digest, "notes": "Новый слой"}

    with pytest.raises(ValueError, match="версии"):
        manifest_json("bad", digest, "")
    with pytest.raises(ValueError, match="SHA256"):
        manifest_json("0.3", "short", "")
    with pytest.raises(ValueError, match="SHA256"):
        manifest_json("0.3", "A" * 64, "")


def test_check_returns_info_only_when_newer_and_valid() -> None:
    digest = "b" * 64
    payload = manifest_json("0.4", digest, "Что нового").encode("utf-8")
    seen_urls: list[str] = []

    def ok_opener(url: str, _timeout: float) -> io.BytesIO:
        seen_urls.append(url)
        return _FakeResponse(payload)

    info = check("0.3", opener=ok_opener)
    assert info is not None
    assert info.version == "0.4"
    assert info.sha256 == digest
    assert info.notes == "Что нового"
    assert info.exe_url == latest_url(EXE_NAME)
    assert seen_urls == [latest_url("latest.json")]

    assert check("0.4", opener=ok_opener) is None
    assert check("0.5", opener=ok_opener) is None

    def fail_opener(_url: str, _timeout: float) -> io.BytesIO:
        raise OSError("offline")

    assert check("0.3", opener=fail_opener) is None
    assert check("0.3", opener=lambda _u, _t: _FakeResponse(b"[]")) is None
    assert check("0.3", opener=lambda _u, _t: _FakeResponse(b'{"version":"bad"}')) is None
    assert (
        check("0.3", opener=lambda _u, _t: _FakeResponse(b'{"version":"0.4","sha256":"short"}'))
        is None
    )


def test_download_verifies_sha256_and_cleans_up_on_error(tmp_path: Path) -> None:
    body = b"MZ" + b"\x00" * 1024 + b"panelizer"
    digest = hashlib.sha256(body).hexdigest()
    info = UpdateInfo(version="0.4", sha256=digest, notes="", exe_url="https://example/p.exe")

    target = tmp_path / NEW_EXE_NAME
    ticks: list[tuple[int, int]] = []
    download(
        info,
        target,
        progress=lambda d, t: ticks.append((d, t)),
        opener=lambda _u, _t: _FakeResponse(body),
    )
    assert target.read_bytes() == body
    assert ticks and ticks[-1] == (len(body), len(body))

    bad_target = tmp_path / "bad.exe"
    with pytest.raises(UpdateError, match="SHA256"):
        download(
            info,
            bad_target,
            opener=lambda _u, _t: _FakeResponse(b"corrupted"),
        )
    assert not bad_target.exists()

    err_target = tmp_path / "err.exe"

    def broken_opener(_u: str, _t: float) -> io.BytesIO:
        raise OSError("network dropped")

    with pytest.raises(UpdateError, match="не удалось"):
        download(info, err_target, opener=broken_opener)
    assert not err_target.exists()


def test_replace_script_and_start_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = replace_script()
    script.encode("ascii")
    assert "\r\n" in script
    assert f"%{DIR_VARIABLE}%" in script
    assert f"%{EXE_VARIABLE}%" in script
    assert OLD_EXE_NAME in script
    assert NEW_EXE_NAME in script
    assert 'del "%~f0"' in script

    calls: list[dict[str, Any]] = []

    def fake_popen(cmd: list[str], **kwargs: Any) -> object:
        calls.append({"cmd": cmd, **kwargs})
        return types.SimpleNamespace(pid=1234)

    monkeypatch.setattr("panelizer.update.subprocess.Popen", fake_popen)
    bat_dir = tmp_path / "Папка с пробелом"
    bat_dir.mkdir()
    bat_path = start_replacement(bat_dir, "МойПанелизатор.exe")
    try:
        assert bat_path.exists()
        assert len(calls) == 1
        assert calls[0]["cmd"][:2] == ["cmd", "/c"]
        assert calls[0]["cwd"] == bat_dir
        assert calls[0]["env"][DIR_VARIABLE] == str(bat_dir)
        assert calls[0]["env"][EXE_VARIABLE] == "МойПанелизатор.exe"
    finally:
        bat_path.unlink(missing_ok=True)
