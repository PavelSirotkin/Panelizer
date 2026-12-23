"""Сборка Panelizer в один exe через Nuitka: `python build.py`.

Скрипт не запускается автоматически в рамках разработки — пользователь
выполняет сборку вручную.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from PIL import Image

from panelizer.update import MANIFEST_NAME, manifest_json
from version import VERSION

__all__ = [
    "FLAVOR_MODULE",
    "ICON_ICO",
    "ICON_PNG",
    "ICON_SIZES",
    "MANIFEST_NAME",
    "OUTPUT_DIR",
    "OUTPUT_FILENAME",
    "SMOKE_TIMEOUT_S",
    "TEST_FLAVOR",
    "build",
    "command",
    "ensure_icon",
    "manifest",
    "release_assets",
    "smoke",
    "windows_version",
    "write_manifest",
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
FLAVOR_MODULE = "_build_flavor"
TEST_FLAVOR = "тест"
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


def command(*, test: bool = False) -> list[str]:
    """Сформировать полную команду сборки Nuitka."""
    win_ver = windows_version(VERSION)
    extra = [f"--include-module={FLAVOR_MODULE}"] if test else []
    return [
        sys.executable,
        "-m",
        "nuitka",
        "--onefile",
        "--enable-plugin=pyside6",
        "--python-flag=no_docstrings",
        # Корневые сертификаты для проверки/скачивания обновлений с GitHub.
        "--include-package-data=certifi",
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
        *extra,
        "main.py",
    ]


def release_assets(output: Path | None = None) -> list[Path]:
    """Список файлов для публикации в GitHub Release."""
    out = HERE / OUTPUT_DIR if output is None else output
    return [out / OUTPUT_FILENAME, out / MANIFEST_NAME]


def write_manifest(notes: str, output: Path | None = None) -> Path:
    """Записать `latest.json` (версия, SHA256 exe, описание изменений)."""
    out = HERE / OUTPUT_DIR if output is None else output
    exe = out / OUTPUT_FILENAME
    digest = hashlib.sha256(exe.read_bytes()).hexdigest()
    path = out / MANIFEST_NAME
    path.write_text(manifest_json(VERSION, digest, notes), encoding="utf-8")
    return path


def manifest(argv: Sequence[str], output: Path | None = None) -> int:
    """`--manifest [что нового]`: записать `latest.json` и вывести файлы релиза."""
    out = HERE / OUTPUT_DIR if output is None else output
    exe = out / OUTPUT_FILENAME
    if not exe.is_file():
        print(f"ОШИБКА: нет {exe} — сначала выполните python build.py")
        return 1
    notes = argv[1] if len(argv) > 1 and argv[1].strip() else ""
    if not notes and (HERE / "RELEASE.md").is_file():
        notes = (HERE / "RELEASE.md").read_text(encoding="utf-8").strip()
    write_manifest(notes, output=out)
    assets = release_assets(output=out)
    missing = [path for path in assets if not path.is_file()]
    if missing:
        print("ОШИБКА: нет файлов релиза: " + ", ".join(str(path) for path in missing))
        return 1
    for path in assets:
        print(path)
    return 0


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


def build(argv: Sequence[str] = ()) -> int:
    """Подготовить иконку, собрать exe через Nuitka и выполнить smoke-проверку.

    Ключи:
      --test              пробная сборка с пометкой «<версия>-тест»
      --manifest [notes]  записать latest.json и вывести список файлов релиза
    """
    if argv and argv[0] == "--manifest":
        return manifest(argv)
    unknown = [arg for arg in argv if arg != "--test"]
    if unknown:
        print(f"Ключи не распознаны: {' '.join(unknown)}; доступны --test и --manifest")
        return 2

    test = "--test" in argv
    ensure_icon()
    cmd = command(test=test)
    print("Запуск:", " ".join(cmd))
    flavor = HERE / f"{FLAVOR_MODULE}.py"
    if test:
        flavor.write_text(f'FLAVOR = "{TEST_FLAVOR}"\n', encoding="utf-8")
    try:
        completed = subprocess.run(cmd, cwd=HERE, check=False)
    finally:
        if test:
            flavor.unlink(missing_ok=True)
    if completed.returncode != 0:
        return completed.returncode

    exe = HERE / OUTPUT_DIR / OUTPUT_FILENAME
    if not smoke(exe):
        return 1
    if test:
        print(f"ПРОБНАЯ сборка {VERSION}-{TEST_FLAVOR}: {exe} (не для публикации)")
    else:
        print(f"Готово: {exe}")
    return 0


if __name__ == "__main__":
    raise SystemExit(build(sys.argv[1:]))
