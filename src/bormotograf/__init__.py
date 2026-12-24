"""Распознавание и синтез русской речи на своём компьютере."""

import re
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent  # скилл этой версии (skill/) и значок (assets/)

try:  # версия - одна, из pyproject.toml через метаданные установленного пакета
    __version__ = version("bormotograf")
except PackageNotFoundError:  # исходники без установки
    __version__ = "неизвестна"


def installed_version():
    """Версия установленного пакета на момент вызова.

    После `bormo update` долгоживущий процесс (MCP-сервер, chat) видит здесь уже
    новую версию, а в __version__ - ту, с которой он запущен.
    """
    try:
        return version("bormotograf")
    except PackageNotFoundError:
        return __version__


def parse_version(text):
    """Ключ сравнения версий: 0.3.0.dev0 старше 0.2.0, но младше 0.3.0; не версия - None."""
    m = re.match(r"(\d+)\.(\d+)\.(\d+)(\.dev\d+)?", text)
    if not m:
        return None
    return (int(m[1]), int(m[2]), int(m[3]), 0 if m[4] else 1)


def _runtime_dir():
    """Linux: без XDG_RUNTIME_DIR - стандартный /run/user/<uid>, если он есть.

    Приложение с урезанным окружением не передаёт эту переменную: Claude Desktop
    запускает расширения (.mcpb) только с HOME, USER, PATH. Без неё libpulse не
    находит сокет PulseAudio и PipeWire - звук недоступен (soundcard падает), а
    журналы захвата уходят из памяти в /tmp. Здесь, при импорте пакета: до звука,
    в каждом процессе bormo (команды, MCP-сервер, сторож, захват)."""
    import os
    import sys

    if not sys.platform.startswith("linux") or os.environ.get("XDG_RUNTIME_DIR"):
        return
    path = f"/run/user/{os.getuid()}"
    if os.path.isdir(path) and os.access(path, os.W_OK | os.X_OK):
        os.environ["XDG_RUNTIME_DIR"] = path


_runtime_dir()
