"""Фоновая проверка и окно обновления собранного exe Panelizer."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QApplication, QMessageBox, QProgressDialog, QWidget

from panelizer.update import (
    EXE_NAME,
    NEW_EXE_NAME,
    UpdateError,
    UpdateInfo,
    check,
    download,
    start_replacement,
)

__all__ = ["TITLE", "AppUpdater", "ask_update", "built_exe", "question"]

logger = logging.getLogger(__name__)

TITLE = "Обновление программы"


def built_exe() -> Path | None:
    """Путь к текущему exe у сборки Nuitka, иначе None (запуск из исходников)."""
    compiled = globals().get("__compiled__")
    if compiled is None:
        return None
    home = Path(str(compiled.containing_dir)).resolve()
    name = Path(str(getattr(compiled, "original_argv0", ""))).name
    return home / (name if name.lower().endswith(".exe") else EXE_NAME)


def question(info: UpdateInfo, current: str) -> str:
    """Текст диалога с предложением обновиться."""
    text = f"Доступна версия {info.version} (у вас {current})."
    if info.notes:
        text += f"\n\nЧто нового:\n{info.notes}"
    return (
        f"{text}\n\n«Обновить» — программа скачает новую версию, закроется, и её "
        "нужно будет открыть заново. «Позже» — спросит при следующем запуске."
    )


class AppUpdater(QObject):
    """Проверка при запуске, скачивание с полосой прогресса и выход для подмены."""

    found = Signal(object)
    progressed = Signal(int, int)
    done = Signal(object)

    def __init__(
        self,
        parent: QWidget,
        current: str,
        exe: Path,
        busy: Callable[[], bool],
        *,
        ask: Callable[[QWidget, str, str], bool] | None = None,
        inform: Callable[[QWidget, str, str, bool], None] | None = None,
        check_update: Callable[[str], UpdateInfo | None] = check,
        fetch: Callable[..., None] = download,
        replace: Callable[[Path, str], object] = start_replacement,
        quit_app: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._parent = parent
        self._current = current
        self._exe = exe
        self._busy = busy
        self._ask = ask or ask_update
        self._inform = inform or _message
        self._check = check_update
        self._fetch = fetch
        self._replace = replace
        self._quit = quit_app or QApplication.quit
        self._dialog: QProgressDialog | None = None
        self.found.connect(self._on_found)
        self.progressed.connect(self._on_progress)
        self.done.connect(self._on_done)

    def start(self) -> threading.Thread:
        """Запустить проверку в фоновом daemon-потоке."""
        worker = threading.Thread(target=self._look, name="panelizer-update", daemon=True)
        worker.start()
        return worker

    def _look(self) -> None:
        info = self._check(self._current)
        if info is not None:
            logger.info("доступна версия %s (у нас %s)", info.version, self._current)
            self.found.emit(info)

    def _on_found(self, info: UpdateInfo) -> None:
        if self._busy():
            logger.info("обновление %s не предложено: открыто модальное окно", info.version)
            return
        if not self._ask(self._parent, TITLE, question(info, self._current)):
            return
        dialog = QProgressDialog(
            f"Скачивание Panelizer {info.version}…", "", 0, 0, self._parent
        )
        dialog.setWindowTitle(TITLE)
        dialog.setCancelButton(None)  # type: ignore[arg-type]
        dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
        dialog.setMinimumDuration(0)
        dialog.show()
        self._dialog = dialog
        threading.Thread(
            target=self._work,
            args=(info,),
            name="panelizer-update-download",
            daemon=True,
        ).start()

    def _work(self, info: UpdateInfo) -> None:
        target = self._exe.with_name(NEW_EXE_NAME)
        try:
            self._fetch(info, target, lambda done, total: self.progressed.emit(done, total))
        except UpdateError as error:
            self.done.emit(str(error))
            return
        except Exception as error:
            logger.exception("обновление программы")
            self.done.emit(f"непредвиденный отказ: {error}")
            return
        self.done.emit(info)

    def _on_progress(self, done: int, total: int) -> None:
        if self._dialog is not None:
            self._dialog.setMaximum(max(total, 0))
            self._dialog.setValue(done if total else 0)

    def _on_done(self, result: object) -> None:
        if self._dialog is not None:
            self._dialog.close()
            self._dialog.deleteLater()
            self._dialog = None
        if not isinstance(result, UpdateInfo):
            self._inform(self._parent, TITLE, f"Программа не обновлена: {result}", False)
            return
        self._inform(
            self._parent,
            TITLE,
            f"Panelizer {result.version} скачана. Программа закроется — "
            "откройте Panelizer заново.",
            True,
        )
        self._replace(self._exe.parent, self._exe.name)
        self._quit()


def ask_update(parent: QWidget, title: str, text: str) -> bool:
    """Окно с кнопками «Обновить» и «Позже»."""
    box = QMessageBox(QMessageBox.Icon.Question, title, text, parent=parent)
    update_btn = box.addButton("Обновить", QMessageBox.ButtonRole.AcceptRole)
    later_btn = box.addButton("Позже", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(update_btn)
    box.setEscapeButton(later_btn)
    box.exec()
    return box.clickedButton() is update_btn


def _message(parent: QWidget, title: str, text: str, ok: bool) -> None:
    func = QMessageBox.information if ok else QMessageBox.warning
    func(parent, title, text)
