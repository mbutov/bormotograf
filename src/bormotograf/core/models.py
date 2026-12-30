"""Служебный каталог bormo и его файлы.

Сами модели, откуда они берутся и где лежат, - у помощника (native/bormotograf/src/models).
"""

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

REPLACE_TRIES = 50  # write_json: попыток подменить файл, занятый читателем (Windows)
REPLACE_PAUSE_S = 0.01


def write_json(path, data, private=False):
    """JSON целиком или никак: читатель не увидит файл пустым или недописанным.

    Пишем рядом и подменяем (os.replace). В Windows подмена не проходит, пока
    файл открыт читателем, - несколько коротких повторов, потом OSError.
    private - файл только для владельца (ключ доступа, отпечатки голосов):
    0600 с момента создания, а не после записи.
    """
    path = Path(path)
    # свой временный файл у каждого потока: state.json пишут и поток источника, и поток фраз
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600 if private else 0o666)
    with open(fd, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False)
    for attempt in range(REPLACE_TRIES):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == REPLACE_TRIES - 1:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(REPLACE_PAUSE_S)


def home():
    """Служебный каталог bormo; то же место знает помощник (models/place.rs)."""
    if os.environ.get("BORMO_MODELS"):
        path = Path(os.environ["BORMO_MODELS"])
    elif sys.platform == "win32":
        path = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "bormotograf"
    else:
        path = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "bormotograf"
    path.mkdir(parents=True, exist_ok=True)
    return path


def journals():
    """Каталог журналов звука (journal.py), только для владельца: в Linux - в памяти
    (XDG_RUNTIME_DIR), в Windows и macOS - во временном каталоге пользователя."""
    base = os.environ.get("XDG_RUNTIME_DIR")
    if base and Path(base).is_dir():
        path = Path(base) / "bormotograf" / "journal"
    else:
        user = os.environ.get("USER") or os.environ.get("USERNAME") or "user"
        parent = Path(tempfile.gettempdir()) / f"bormotograf-{user}"
        if sys.platform != "win32" and not _own_dir(parent):
            parent = home() / "runtime"  # имя в /tmp предсказуемо: каталог занял кто-то другой
        path = parent / "journal"
    path.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        os.chmod(path.parent, 0o700)
    return path


def _own_dir(path):
    """Каталог наш: создан сейчас или уже есть, настоящий (не ссылка) и принадлежит этому пользователю."""
    import stat

    try:
        os.mkdir(path, 0o700)
        return True
    except FileExistsError:
        info = os.lstat(path)
        return stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
    except OSError:
        return False


def pid_alive(pid):
    """Процесс с таким номером существует (сам номер мог достаться другому процессу)."""
    if sys.platform == "win32":
        import ctypes

        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        kernel.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel.CloseHandle(handle)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except OSError:  # чужой процесс - но он есть
        return True
    return True
