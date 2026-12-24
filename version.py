"""Номер версии приложения — единственный источник для окна и сборки."""

from __future__ import annotations

import importlib

__all__ = ["LABEL", "VERSION"]

VERSION = "0.4"


def _flavor() -> str:
    """Пометка пробной сборки; пусто — сборка выпуска или запуск из исходников."""
    try:
        module = importlib.import_module("_build_flavor")
    except ImportError:
        return ""
    return str(getattr(module, "FLAVOR", ""))


#: Как версия показывается человеку (заголовок окна).
LABEL = f"{VERSION}-{_flavor()}" if _flavor() else VERSION
