"""Обновление приложения Panelizer через GitHub Releases (по образцу ALIS)."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import ssl
import subprocess
import tempfile
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

__all__ = [
    "CHECK_TIMEOUT_S",
    "DIR_VARIABLE",
    "DOWNLOAD_TIMEOUT_S",
    "EXE_NAME",
    "EXE_VARIABLE",
    "MANIFEST_NAME",
    "NEW_EXE_NAME",
    "OLD_EXE_NAME",
    "REPOSITORY",
    "UpdateError",
    "UpdateInfo",
    "check",
    "download",
    "is_newer",
    "latest_url",
    "manifest_json",
    "parse_version",
    "replace_script",
    "start_replacement",
    "tls_context",
]

logger = logging.getLogger(__name__)

REPOSITORY = "PavelSirotkin/Panelizer"
MANIFEST_NAME = "latest.json"
EXE_NAME = "Panelizer.exe"
NEW_EXE_NAME = "Panelizer.new.exe"
OLD_EXE_NAME = "Panelizer.old.exe"

DIR_VARIABLE = "PANELIZER_UPDATE_DIR"
EXE_VARIABLE = "PANELIZER_UPDATE_EXE"

CHECK_TIMEOUT_S = 5.0
DOWNLOAD_TIMEOUT_S = 30.0

_VERSION = re.compile(r"^(\d+)\.(\d+)(?:\.(\d+))?$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")

Opener = Callable[[str, float], IO[bytes]]


class UpdateError(Exception):
    """Обновление не удалось — текстом, пригодным для показа пользователю."""


@dataclass(frozen=True, slots=True)
class UpdateInfo:
    """Метаданные доступного релиза."""

    version: str
    sha256: str
    notes: str
    exe_url: str


def latest_url(name: str, repository: str = REPOSITORY) -> str:
    return f"https://github.com/{repository}/releases/latest/download/{name}"


def parse_version(text: str) -> tuple[int, int, int] | None:
    """«0.3» -> (0, 3, 0), «1.2.4» -> (1, 2, 4); остальное — None."""
    found = _VERSION.match(text.strip()) if isinstance(text, str) else None
    if found is None:
        return None
    major_s, minor_s, patch_s = found.groups()
    return (int(major_s), int(minor_s), int(patch_s) if patch_s is not None else 0)


def is_newer(remote: str, local: str) -> bool:
    """Строго новее. Неразборная версия с любой стороны — False."""
    theirs, ours = parse_version(remote), parse_version(local)
    return theirs is not None and ours is not None and theirs > ours


def manifest_json(version: str, sha256: str, notes: str) -> str:
    """Сформировать текст `latest.json` для публикации релиза."""
    if parse_version(version) is None:
        raise ValueError(f"некорректный формат версии: {version!r}")
    if not _SHA256.match(sha256):
        raise ValueError(f"SHA256 {sha256!r}: требуется 64 hex-символа в нижнем регистре")
    data = {"version": version, "sha256": sha256, "notes": notes}
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def tls_context() -> ssl.SSLContext:
    """Контекст TLS с корневыми сертификатами из `certifi`."""
    import certifi

    return ssl.create_default_context(cafile=certifi.where())


def _open(url: str, timeout: float) -> IO[bytes]:
    request = urllib.request.Request(url, headers={"User-Agent": "Panelizer-updater"})
    response: IO[bytes] = urllib.request.urlopen(
        request, timeout=timeout, context=tls_context()
    )
    return response


def check(
    current: str,
    *,
    opener: Opener = _open,
    repository: str = REPOSITORY,
    timeout: float = CHECK_TIMEOUT_S,
) -> UpdateInfo | None:
    """Вернуть свежий релиз, если он новее `current`; иначе None.

    Отсутствие сети, таймаут или битый манифест молча возвращают None.
    """
    try:
        with opener(latest_url(MANIFEST_NAME, repository), timeout) as response:
            data: Any = json.loads(response.read().decode("utf-8"))
    except Exception as error:
        logger.info("проверка обновления не удалась: %s", error)
        return None
    if not isinstance(data, dict):
        logger.warning("манифест обновления не словарь: %r", data)
        return None
    version = str(data.get("version", "")).strip()
    sha256 = str(data.get("sha256", "")).strip().lower()
    if parse_version(version) is None or not _SHA256.match(sha256):
        logger.warning("манифест обновления негоден: версия %r, sha256 %r", version, sha256)
        return None
    if not is_newer(version, current):
        return None
    return UpdateInfo(
        version=version,
        sha256=sha256,
        notes=str(data.get("notes", "")).strip(),
        exe_url=latest_url(EXE_NAME, repository),
    )


def download(
    info: UpdateInfo,
    target: Path,
    progress: Callable[[int, int], None] | None = None,
    *,
    opener: Opener = _open,
    timeout: float = DOWNLOAD_TIMEOUT_S,
) -> None:
    """Скачать exe в `target` и сверить SHA256; при ошибке удалить файл."""
    digest = hashlib.sha256()
    try:
        with opener(info.exe_url, timeout) as response, target.open("wb") as out:
            total = int(getattr(response, "headers", {}).get("Content-Length") or 0)
            done = 0
            while chunk := response.read(64 * 1024):
                out.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if progress is not None:
                    progress(done, total)
    except Exception as error:
        target.unlink(missing_ok=True)
        raise UpdateError(f"скачать {EXE_NAME} не удалось: {error}") from error
    if digest.hexdigest() != info.sha256:
        target.unlink(missing_ok=True)
        raise UpdateError(
            f"скачанный {EXE_NAME} не совпал с релизом (SHA256) — обновление не ставится"
        )


def replace_script() -> str:
    """Чистый ASCII CRLF `.bat` для безопасной подмены exe после выхода."""
    folder = f"%{DIR_VARIABLE}%"
    exe = f"%{EXE_VARIABLE}%"
    lines = [
        "@echo off",
        f'cd /d "{folder}" || goto end',
        "set /a tries=0",
        ":wait",
        "ping -n 2 127.0.0.1 >nul",
        f'move /Y "{exe}" "{OLD_EXE_NAME}" >nul 2>nul',
        "if not errorlevel 1 goto replace",
        "set /a tries+=1",
        "if %tries% geq 60 goto end",
        "goto wait",
        ":replace",
        f'move /Y "{NEW_EXE_NAME}" "{exe}" >nul',
        f'if errorlevel 1 move /Y "{OLD_EXE_NAME}" "{exe}" >nul',
        ":end",
        '(goto) 2>nul & del "%~f0"',
    ]
    return "\r\n".join(lines) + "\r\n"


def start_replacement(directory: Path, exe_name: str = EXE_NAME) -> Path:
    """Записать временный `.bat` и запустить его скрытым процессом cmd."""
    handle, name = tempfile.mkstemp(suffix="_panelizer_update.bat")
    try:
        with os.fdopen(handle, "w", encoding="ascii", newline="") as script:
            script.write(replace_script())
    except Exception:
        Path(name).unlink(missing_ok=True)
        raise
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    )
    environment = {**os.environ, DIR_VARIABLE: str(directory), EXE_VARIABLE: exe_name}
    subprocess.Popen(
        ["cmd", "/c", name],
        creationflags=flags,
        close_fds=True,
        cwd=directory,
        env=environment,
    )
    return Path(name)
