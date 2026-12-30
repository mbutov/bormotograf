"""Где лежит помощник bormotograf (пакет bormotograf-native); что он умеет - в system/native.py."""

import os
from pathlib import Path

NO_HELPER = ("нет помощника bormotograf (пакет bormotograf-native): без него bormo не слышит, не играет "
             "звук и не скачивает модели - переустановите bormotograf")


def path():
    """Путь к помощнику или None."""
    override = os.environ.get("BORMO_NATIVE")
    if override:
        return None if override == "off" else Path(override)
    try:
        from bormotograf_native import EXECUTABLE
    except ImportError:  # помощника нет в этой системе
        return None
    return EXECUTABLE if EXECUTABLE.is_file() else None


def required():
    """Путь к помощнику; нет его - SystemExit."""
    found = path()
    if found is None:
        raise SystemExit(NO_HELPER)
    return found


def error(stderr, code):
    """Причина сбоя помощника из его stderr, без приставки "помощник: "."""
    lines = [line.strip() for line in stderr.decode("utf-8", errors="replace").splitlines() if line.strip()]
    if not lines:
        return f"помощник bormotograf вышел с кодом {code}"
    return lines[-1].removeprefix("помощник: ")
