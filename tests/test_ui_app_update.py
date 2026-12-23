"""UI-тесты фонового автообновления panelizer.ui.app_update."""

from __future__ import annotations

import os
import types
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QWidget
from pytestqt.qtbot import QtBot

from panelizer.ui import app_update
from panelizer.ui.app_update import AppUpdater, built_exe, question
from panelizer.update import NEW_EXE_NAME, UpdateError, UpdateInfo


def _sample_info() -> UpdateInfo:
    return UpdateInfo(
        version="0.4",
        sha256="c" * 64,
        notes="Новый слой",
        exe_url="https://example.invalid/Panelizer.exe",
    )


def test_built_exe_source_and_nuitka(monkeypatch: object, tmp_path: Path) -> None:
    assert built_exe() is None
    assert isinstance(monkeypatch, object)

    fake = types.SimpleNamespace(
        containing_dir=str(tmp_path),
        original_argv0=str(tmp_path / "CustomName.exe"),
    )
    app_update.__dict__["__compiled__"] = fake
    try:
        assert built_exe() == tmp_path.resolve() / "CustomName.exe"
    finally:
        app_update.__dict__.pop("__compiled__", None)


def test_question_contains_versions_and_notes() -> None:
    text = question(_sample_info(), "0.3")
    assert "0.4" in text
    assert "0.3" in text
    assert "Новый слой" in text


def test_updater_accept_downloads_replaces_and_quits(qtbot: QtBot, tmp_path: Path) -> None:
    parent = QWidget()
    qtbot.addWidget(parent)
    exe = tmp_path / "Panelizer.exe"
    exe.write_bytes(b"old")

    events: list[str] = []
    replaced: list[tuple[Path, str]] = []
    fetched: list[Path] = []
    informs: list[tuple[str, bool]] = []

    def fake_fetch(_info: UpdateInfo, target: Path, progress: object) -> None:
        fetched.append(target)
        assert callable(progress)
        progress(50, 100)
        progress(100, 100)
        target.write_bytes(b"new")

    updater = AppUpdater(
        parent,
        "0.3",
        exe,
        busy=lambda: False,
        ask=lambda _p, _t, _m: True,
        inform=lambda _p, _t, msg, ok: informs.append((msg, ok)),
        check_update=lambda _cur: _sample_info(),
        fetch=fake_fetch,
        replace=lambda d, name: replaced.append((d, name)),
        quit_app=lambda: events.append("quit"),
    )
    updater.start()
    qtbot.waitUntil(lambda: "quit" in events, timeout=5000)

    assert fetched == [tmp_path / NEW_EXE_NAME]
    assert replaced == [(tmp_path, "Panelizer.exe")]
    assert informs and informs[-1][1] is True


def test_updater_skips_when_busy_or_declined(qtbot: QtBot, tmp_path: Path) -> None:
    parent = QWidget()
    qtbot.addWidget(parent)
    asked: list[str] = []
    fetched: list[Path] = []

    busy_updater = AppUpdater(
        parent,
        "0.3",
        tmp_path / "Panelizer.exe",
        busy=lambda: True,
        ask=lambda _p, _t, m: (asked.append(m), True)[1],
        inform=lambda *_args: None,
        check_update=lambda _cur: _sample_info(),
        fetch=lambda _i, target, _p: fetched.append(target),
        replace=lambda _d, _n: None,
        quit_app=lambda: None,
    )
    worker = busy_updater.start()
    worker.join(timeout=3.0)
    qtbot.wait(50)
    assert asked == []
    assert fetched == []

    decline_updater = AppUpdater(
        parent,
        "0.3",
        tmp_path / "Panelizer.exe",
        busy=lambda: False,
        ask=lambda _p, _t, m: (asked.append(m), False)[1],
        inform=lambda *_args: None,
        check_update=lambda _cur: _sample_info(),
        fetch=lambda _i, target, _p: fetched.append(target),
        replace=lambda _d, _n: None,
        quit_app=lambda: None,
    )
    worker2 = decline_updater.start()
    worker2.join(timeout=3.0)
    qtbot.waitUntil(lambda: len(asked) == 1, timeout=3000)
    assert fetched == []


def test_updater_reports_download_error_without_quitting(qtbot: QtBot, tmp_path: Path) -> None:
    parent = QWidget()
    qtbot.addWidget(parent)
    informs: list[tuple[str, bool]] = []
    events: list[str] = []

    def fail_fetch(_info: UpdateInfo, _target: Path, _progress: object) -> None:
        raise UpdateError("SHA256 mismatch")

    updater = AppUpdater(
        parent,
        "0.3",
        tmp_path / "Panelizer.exe",
        busy=lambda: False,
        ask=lambda _p, _t, _m: True,
        inform=lambda _p, _t, msg, ok: informs.append((msg, ok)),
        check_update=lambda _cur: _sample_info(),
        fetch=fail_fetch,
        replace=lambda _d, _n: events.append("replace"),
        quit_app=lambda: events.append("quit"),
    )
    updater.start()
    qtbot.waitUntil(lambda: len(informs) == 1, timeout=5000)
    assert informs[0][1] is False
    assert "SHA256 mismatch" in informs[0][0]
    assert events == []
