"""Точка входа приложения Panelizer."""

from __future__ import annotations

import argparse
import sys

from PySide6.QtWidgets import QApplication

from panelizer.ui.app_update import AppUpdater, built_exe
from panelizer.ui.main_window import MainWindow
from panelizer.ui.theme import apply_theme
from version import VERSION


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Панелизатор Gerber-файлов")
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="Проверить создание главного окна и сразу завершиться",
    )
    args = parser.parse_args(argv)

    app = QApplication(sys.argv[:1])
    app.setApplicationName("Panelizer")
    app.setApplicationVersion(VERSION)
    apply_theme(app)

    window = MainWindow()
    if args.smoke:
        if VERSION not in window.windowTitle():
            return 2
        if window.windowIcon().isNull():
            return 3
        window.close()
        return 0

    window.show()
    exe = built_exe()
    _updater: AppUpdater | None = None
    if exe is not None:
        _updater = AppUpdater(
            window,
            VERSION,
            exe,
            busy=lambda: QApplication.activeModalWidget() is not None,
        )
        _updater.start()
    return int(app.exec())


if __name__ == "__main__":
    raise SystemExit(main())
