"""Чем bormo запускает программы и свои модули: только установленным, от текущего каталога это не зависит."""

import os
import shutil
import sys
from pathlib import Path


def python(module, *args):
    """Команда: модуль bormo этим же Python; -P - без текущего каталога в поиске модулей."""
    return [sys.executable, "-P", "-m", module, *args]


def which(name):
    """Полный путь программы из PATH или None; текущий каталог не смотрится и в Windows."""
    if sys.platform != "win32":
        return shutil.which(name)
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        # с каталогом в имени shutil.which перебирает только расширения PATHEXT
        found = shutil.which(os.path.join(folder, name)) if os.path.isabs(folder) else None
        if found:
            return found
    return None


def path(name):
    """Чем запускать программу name: в Windows - всегда полный путь (нет такой - FileNotFoundError при запуске)."""
    return name if sys.platform != "win32" else which(name) or str(system32(f"{name}.exe"))


def system32(*parts):
    """Программа из самой Windows."""
    return Path(os.environ.get("SystemRoot", r"C:\Windows"), "System32", *parts)
