"""Где лежит помощник bormotograf (пакет bormotograf-native); что он умеет - в system/native.py."""

import importlib.util
import json
import os
import subprocess
import sys
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path

from .. import PACKAGE_DIR, installed_version

NO_HELPER = ("нет помощника bormotograf (пакет bormotograf-native): без него bormo не слышит, не играет "
             "звук и не скачивает модели - переустановите bormotograf")
FAILURE_S = 30  # запись ошибки: дольше не ждать
KILLED = -9  # код процесса, снятого сигналом KILL
ENTRY = "BORMO_ENTRY"  # для помощника: откуда запущен bormo (entry.rs)
LIBRARIES = {"win32": "sherpa-onnx-c-api.dll", "darwin": "libsherpa-onnx-c-api.dylib"}
LINUX_LIBRARY = "libsherpa-onnx-c-api.so"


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


def library():
    """Файл библиотеки sherpa-onnx из пакета sherpa-onnx-core или None: модели помощник считает ею."""
    name = LIBRARIES.get(sys.platform, LINUX_LIBRARY)
    spec = importlib.util.find_spec("sherpa_onnx")
    for folder in spec.submodule_search_locations if spec else ():
        found = Path(folder) / "lib" / name
        if found.is_file():
            return found
    return None


def packages_dir():
    """Каталог пакетов этого окружения; у bormo из исходников сам пакет лежит не там."""
    try:
        return Path(distribution("bormotograf").locate_file(""))
    except PackageNotFoundError:
        return PACKAGE_DIR.parent


def environment():
    """Окружение помощника, который выполняет команду bormo или говорит с фоновым процессом."""
    found = library()
    entry = {"version": installed_version(), "program": os.path.abspath(sys.argv[0]), "python": sys.executable,
             "pid": os.getpid(), "package": str(PACKAGE_DIR), "packages": str(packages_dir()),
             "library": found and str(found)}
    return {**os.environ, ENTRY: json.dumps(entry)}


def run(*args):
    """Выполнить команду помощника; её сообщения - в stderr этого процесса."""
    sys.stderr.flush()  # помощник пишет в тот же поток
    return subprocess.run([str(required()), *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          env=environment(), check=False)


def record_failure(command, trace):
    """Записать непойманную ошибку в errors.log; путь журнала или None: журнал не должен сам ронять команду.

    command - командная строка без текста и личного; личное из трассировки уберёт помощник."""
    try:
        done = subprocess.run([str(required()), "failure", command], input=trace.encode("utf-8", "replace"),
                              capture_output=True, env=environment(), timeout=FAILURE_S, check=False)
    except (SystemExit, OSError, subprocess.SubprocessError):
        return None
    return done.stdout.decode("utf-8", "replace").strip() or None


def error(stderr, code):
    """Причина сбоя помощника из его stderr, без приставки "помощник: "."""
    if code == KILLED:  # последняя строка stderr тут ни при чём
        return "процесс завершён снаружи (сигнал 9): возможно, системе не хватило памяти"
    lines = [line.strip() for line in stderr.decode("utf-8", errors="replace").splitlines() if line.strip()]
    if not lines:
        return f"помощник bormotograf вышел с кодом {code}"
    return lines[-1].removeprefix("помощник: ")


def ask(*args, timeout):
    """Ответ команды помощника, которая ничего не скачивает; отказ - SystemExit."""
    result = subprocess.run([str(required()), *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
                            check=False)
    return answer(result.stdout, result.returncode, result.stderr)


def answer(stdout, code, stderr=b""):
    """Ответ команды строкой JSON; отказ - OSError, если виновата сеть или диск, иначе SystemExit."""
    if not stdout:
        raise SystemExit(error(stderr, code))
    found = json.loads(stdout)
    if code:
        raise (OSError if found["download"] else SystemExit)(found["failed"])
    return found
