"""Нативный помощник Бормотографа: исполняемый файл bormotograf лежит в этом пакете.

Не в каталоге команд окружения: там bormo и bormotograf - команды самого
bormotograf (#119). Переносит его сюда сборка пакета, build_native.py.
"""

import sys
from pathlib import Path

EXECUTABLE = Path(__file__).with_name("bormotograf.exe" if sys.platform == "win32" else "bormotograf")
