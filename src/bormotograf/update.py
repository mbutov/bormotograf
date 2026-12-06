"""Новая версия: проверка при запуске и команда bormo update.

Раз в сутки при запуске читает с PyPI последнюю выпущенную версию и
запоминает её в кэше моделей (update.json). Если она новее установленной,
печатает в stderr, что можно запустить bormo update: stdout команд читают
агенты, его не трогаем. Без сети проверка молча пропускается и до следующих
суток не повторяется. Отключить - BORMO_NO_UPDATE_CHECK=1.

bormo update ставит пакет с PyPI через uv (`uv tool install`), Silero (torch)
сохраняет, если он уже стоит. ensure_torch ставит torch при первом
`bormo say --engine silero`.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from . import models

PACKAGE = "bormotograf"
PYPI = f"https://pypi.org/pypi/{PACKAGE}/json"
SITE = "https://mbutov.github.io/bormotograf"
CHANGES = f"{SITE}/changes/"
PERIOD_S = 24 * 3600
TIMEOUT_S = 2
FETCH_TIMEOUT_S = 30
RELEASE = re.compile(r"^\d+\.\d+\.\d+$")
PYTORCH_CPU = "https://download.pytorch.org/whl/cpu"


def parse(version):
    """Ключ сравнения: 0.3.0.dev0 старше 0.2.0, но младше 0.3.0."""
    m = re.match(r"(\d+)\.(\d+)\.(\d+)(\.dev\d+)?", version)
    if not m:
        return None
    return (int(m[1]), int(m[2]), int(m[3]), 0 if m[4] else 1)


def releases(data):
    """Выпущенные версии из ответа PyPI: только X.Y.Z, без отозванных."""
    return {v for v, files in data.get("releases", {}).items()
            if RELEASE.match(v) and files and not all(f.get("yanked") for f in files)}


def fetch_versions(timeout=TIMEOUT_S):
    with urllib.request.urlopen(PYPI, timeout=timeout) as response:
        return releases(json.load(response))


def _remember(found):
    path = models.home() / "update.json"
    try:
        tmp = path.with_suffix(f".{os.getpid()}.tmp")  # запусков бывает несколько сразу
        tmp.write_text(json.dumps({"checked": time.time(), "latest": found}), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def latest():
    """Последняя выпущенная версия: из кэша, если он моложе суток."""
    path = models.home() / "update.json"
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
        if time.time() - cached["checked"] < PERIOD_S:
            return cached["latest"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    try:
        versions = fetch_versions()
        found = max(versions, key=parse) if versions else None
    except Exception:  # нет сети, PyPI - не мешаем работе
        found = None
    _remember(found)
    return found


def notify(current):
    if os.environ.get("BORMO_NO_UPDATE_CHECK"):
        return
    new = latest()
    if not new or not parse(current) or parse(new) <= parse(current):
        return
    print(f"# доступна bormotograf {new} (установлена {current}), что нового - {CHANGES}\n"
          f"# обновить: bormo update", file=sys.stderr, flush=True)


# --- bormo update ------------------------------------------------------------


def _find_uv():
    found = shutil.which("uv")
    if found:
        return found
    name = "uv.exe" if sys.platform == "win32" else "uv"
    for folder in (Path.home() / ".local" / "bin", Path.home() / ".cargo" / "bin"):
        if (folder / name).is_file():
            return str(folder / name)
    return None


def _uv_output(uv, *args):
    return subprocess.run([uv, *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", check=True).stdout


def _uv_tool_install(uv):
    """True, если bormotograf поставлен `uv tool install`."""
    try:
        tools = Path(_uv_output(uv, "tool", "dir").strip()).resolve()
    except (OSError, subprocess.CalledProcessError):
        return False
    return Path(sys.prefix).resolve().parent == tools


def _uv_env(uv):
    """Сертификаты системы: за прокси компании PyPI открывается только с ними."""
    env = {**os.environ, "BORMO_NO_UPDATE_CHECK": "1"}
    if "UV_SYSTEM_CERTS" in env or "UV_NATIVE_TLS" in env:
        return env
    try:
        modern = "--system-certs" in _uv_output(uv, "help")
    except (OSError, subprocess.CalledProcessError):
        modern = True
    env["UV_SYSTEM_CERTS" if modern else "UV_NATIVE_TLS"] = "1"
    return env


def _torch_installed():
    import importlib.util

    return importlib.util.find_spec("torch") is not None


def _torch_args(uv, *command):
    """torch для процессора: сборка под видеокарту весит несколько гигабайт."""
    try:
        if "--torch-backend" in _uv_output(uv, *(command or ("tool", "install")), "--help"):
            return ["--torch-backend", "cpu"]
    except (OSError, subprocess.CalledProcessError):
        pass
    return ["--index", PYTORCH_CPU, "--index-strategy", "unsafe-best-match"]


def ensure_torch():
    """torch для Silero - при первом `say --engine silero`: в окружение bormotograf
    добавляются только новые пакеты, сама утилита не переставляется (в Windows
    её файлы заняты). `bormo update` потом сохраняет torch."""
    if _torch_installed():
        return
    uv = _find_uv()
    if not uv:
        raise SystemExit(f"для Silero нужен torch: {sys.executable} -m pip install torch --index-url {PYTORCH_CPU}")
    print("для Silero ставлю torch, один раз: скачать около 200 МБ, на диске около 800 МБ",
          file=sys.stderr, flush=True)
    command = [uv, "pip", "install", "--python", sys.executable, "torch", *_torch_args(uv, "pip", "install")]
    code = subprocess.run(command, stdin=subprocess.DEVNULL, env=_uv_env(uv)).returncode
    import importlib

    importlib.invalidate_caches()
    if code or not _torch_installed():
        raise SystemExit(f"не удалось поставить torch (код {code}), команда: {' '.join(command)}")


# Windows: запущенный bormo.exe (запускатель uv) держит свой файл открытым, его
# нельзя ни заменить, ни переименовать, и uv tool install падает. Поэтому uv
# запускает помощник на базовом Python (не из окружения bormotograf) после
# выхода этого процесса и его запускателя; вывод - в ту же консоль.
HELPER = r"""
import ctypes, json, os, subprocess, sys, time
sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")
job = json.loads(sys.argv[1])
kernel = ctypes.windll.kernel32
handle = kernel.OpenProcess(0x00100000, False, job["pid"])  # SYNCHRONIZE
if handle:
    kernel.WaitForSingleObject(handle, 60000)
    kernel.CloseHandle(handle)
exe = job["exe"]
for _ in range(300):  # запускатель выходит следом за процессом
    try:
        if os.path.exists(exe):
            os.replace(exe, exe + ".check")
            os.replace(exe + ".check", exe)
        break
    except OSError:
        time.sleep(0.1)
code = subprocess.run(job["command"], stdin=subprocess.DEVNULL).returncode
print(job["fail"].format(code=code) if code else job["ok"], file=sys.stderr if code else sys.stdout, flush=True)
sys.exit(code)
"""


def _base_python():
    """Python, на котором построено окружение bormotograf: uv его не трогает."""
    base = getattr(sys, "_base_executable", None)
    if base and Path(base).is_file() and Path(sys.prefix).resolve() not in Path(base).resolve().parents:
        return base
    return None


def _install_after_exit(uv, command, ok, fail):
    """Windows: запустить uv tool install после выхода bormo. False - не вышло."""
    python = _base_python()
    if not python:
        return False
    try:
        exe = Path(_uv_output(uv, "tool", "dir", "--bin").strip()) / "bormo.exe"
    except (OSError, subprocess.CalledProcessError):
        return False
    job = {"pid": os.getpid(), "exe": str(exe), "command": command, "ok": ok, "fail": fail}
    subprocess.Popen([python, "-I", "-c", HELPER, json.dumps(job)], env=_uv_env(uv),
                     stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=sys.stderr,
                     creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    return True


def run(current, wanted=None):
    """bormo update [ВЕРСИЯ]: поставить последнюю или указанную версию."""
    try:
        versions = fetch_versions(FETCH_TIMEOUT_S)
    except Exception as e:
        print(f"не удалось открыть {PYPI}: {e}", file=sys.stderr)
        return 1
    if not versions:
        print(f"на PyPI нет выпусков {PACKAGE}", file=sys.stderr)
        return 1
    newest = max(versions, key=parse)
    _remember(newest)
    target = wanted or newest
    if target not in versions:
        print(f"версии {target} нет, выпущены: {', '.join(sorted(versions, key=parse))}", file=sys.stderr)
        return 1
    if target == current:
        print(f"уже установлена {PACKAGE} {current}" + (", она последняя" if target == newest else ""))
        return 0
    if not wanted and parse(current) and parse(target) < parse(current):
        print(f"установлена {PACKAGE} {current}, она новее выпущенной {target}")
        return 0

    uv = _find_uv()
    if not uv or not _uv_tool_install(uv):
        print(f"{PACKAGE} поставлен не через uv tool install, обновить: pipx upgrade {PACKAGE} "
              f"или pip install -U {PACKAGE}", file=sys.stderr)
        return 1
    from . import server

    server.stop(quiet=True)  # в Windows его файлы заняты, обновить их нельзя
    silero = _torch_installed()
    # Python 3.13, как в установщике: для самого нового у sherpa-onnx может не
    # быть готового пакета
    # --refresh-package: список версий с PyPI заново, кэш uv может не знать новую
    command = [uv, "tool", "install", "--force", "--python", "3.13", "--refresh-package", PACKAGE,
               f"{PACKAGE}[silero]=={target}" if silero else f"{PACKAGE}=={target}"]
    if silero:
        command += _torch_args(uv)
    ok = f"готово: {PACKAGE} {target}, что нового - {CHANGES}"
    fail = f"uv завершился с кодом {{code}}, команда: {' '.join(command)}"
    if sys.platform == "win32" and _install_after_exit(uv, command, ok, fail):
        print(f"ставлю {PACKAGE} {target} после выхода этой команды, дождитесь строки \"готово\"",
              file=sys.stderr, flush=True)
        return 0
    print(f"ставлю {PACKAGE} {target}", file=sys.stderr, flush=True)
    code = subprocess.run(command, stdin=subprocess.DEVNULL, env=_uv_env(uv)).returncode
    if code:
        print(fail.format(code=code), file=sys.stderr)
        return code
    print(ok)
    return 0
