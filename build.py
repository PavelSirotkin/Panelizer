"""Сборка Panelizer в один exe через Nuitka: `python build.py`.

Скрипт не запускается автоматически в рамках разработки — пользователь
выполняет сборку вручную.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from PIL import Image

from version import VERSION

__all__ = [
    "ICON_ICO",
    "ICON_PNG",
    "ICON_SIZES",
    "OUTPUT_DIR",
    "OUTPUT_FILENAME",
    "SMOKE_TIMEOUT_S",
    "build",
    "command",
    "ensure_icon",
    "smoke",
    "windows_version",
]

HERE = Path(__file__).resolve().parent
ICON_PNG = HERE / "icon.png"
ICON_ICO = HERE / "icon.ico"
ICON_SIZES: tuple[tuple[int, int], ...] = (
    (16, 16),
    (24, 24),
    (32, 32),
    (48, 48),
    (64, 64),
    (128, 128),
    (256, 256),
)

OUTPUT_DIR = "dist-nuitka"
OUTPUT_FILENAME = "Panelizer.exe"
SMOKE_TIMEOUT_S = 120


def windows_version(ver: str) -> str:
    """Преобразовать версию вида '<x.x>' в формат Windows PE '<x.x.0.0>'."""
    parts = ver.strip().split(".")
    if not parts or not all(p.isdigit() for p in parts) or len(parts) > 4:
        raise ValueError(f"некорректный формат версии: {ver!r}")
    padded = parts + ["0"] * (4 - len(parts))
    return ".".join(padded)


def ensure_icon(png_path: Path = ICON_PNG, ico_path: Path = ICON_ICO) -> Path:
    """Сгенерировать многоразмерный icon.ico из icon.png, если устарел или отсутствует."""
    if not png_path.exists():
        raise FileNotFoundError(f"не найден файл иконки: {png_path}")

    needs_build = (
        not ico_path.exists()
        or ico_path.stat().st_mtime < png_path.stat().st_mtime
    )
    if needs_build:
        with Image.open(png_path) as raw:
            rgba = raw.convert("RGBA")
            rgba.save(ico_path, format="ICO", sizes=list(ICON_SIZES))
    return ico_path


def command() -> list[str]:
    """Сформировать полную команду сборки Nuitka."""
    win_ver = windows_version(VERSION)
    return [
        sys.executable,
        "-m",
        "nuitka",
        "--onefile",
        "--enable-plugin=pyside6",
        "--python-flag=no_docstrings",
        "--nofollow-import-to=pytest",
        "--nofollow-import-to=pytestqt",
        "--nofollow-import-to=mypy",
        "--nofollow-import-to=ruff",
        "--nofollow-import-to=tkinter",
        "--nofollow-import-to=win32api",
        "--nofollow-import-to=win32evtlog",
        "--nofollow-import-to=pythoncom",
        "--nofollow-import-to=pywintypes",
        "--nofollow-import-to=win32com",
        "--windows-console-mode=disable",
        "--windows-icon-from-ico=icon.ico",
        "--include-data-files=icon.ico=icon.ico",
        f"--file-version={win_ver}",
        f"--product-version={win_ver}",
        "--product-name=Panelizer",
        "--assume-yes-for-downloads",
        # Очистка кэша ccache защищает от подмены payload между проектами с main.py.
        "--clean-cache=ccache",
        f"--output-dir={OUTPUT_DIR}",
        f"--output-filename={OUTPUT_FILENAME}",
        "main.py",
    ]


def smoke(exe: Path) -> bool:
    """Запустить собранный exe с ключом --smoke и проверить код выхода 0."""
    if not exe.exists():
        print(f"ОШИБКА: не найден exe: {exe}")
        return False
    try:
        completed = subprocess.run(
            [str(exe), "--smoke"],
            timeout=SMOKE_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired:
        print(f"ОШИБКА: превышено время ожидания --smoke ({SMOKE_TIMEOUT_S} с)")
        return False
    if completed.returncode != 0:
        print(f"ОШИБКА: --smoke завершился с кодом {completed.returncode}")
        return False
    return True


def build() -> int:
    """Подготовить иконку, собрать exe через Nuitka и выполнить smoke-проверку."""
    ensure_icon()
    cmd = command()
    print("Запуск:", " ".join(cmd))
    completed = subprocess.run(cmd, cwd=HERE, check=False)
    if completed.returncode != 0:
        return completed.returncode

    exe = HERE / OUTPUT_DIR / OUTPUT_FILENAME
    if not smoke(exe):
        return 1
    print(f"Готово: {exe}")
    return 0


if __name__ == "__main__":
    raise SystemExit(build())
