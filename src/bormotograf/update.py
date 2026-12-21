"""Новая версия: проверка при запуске и команда bormo update.

Раз в сутки (update_check_period в ~/.config/bormotograf/config.json) при
запуске в фоне читает с PyPI последнюю выпущенную версию и запоминает её в
кэше моделей (update.json), команду не задерживает. Если версия из кэша новее
установленной, печатает в stderr, что можно запустить bormo update: stdout
команд читают агенты, его не трогаем. Новую версию bormo называет со
следующего запуска. Без сети проверка молча пропускается и до следующего
срока не повторяется. Срок задаёт `bormo update --check-period 12h|3d|2w|1m`,
0 - не проверять; BORMO_NO_UPDATE_CHECK=1 - не проверять в этом запуске.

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
import threading
import time
from pathlib import Path

from . import models

PACKAGE = "bormotograf"
PYPI = f"https://pypi.org/pypi/{PACKAGE}/json"
SITE = "https://mbutov.github.io/bormotograf"
CHANGES = f"{SITE}/changes/"
CHECK_PERIOD = "1d"  # по умолчанию - раз в сутки
UNITS = {"h": 3600, "d": 86400, "w": 7 * 86400, "m": 30 * 86400}  # m - месяц
PERIOD = re.compile(r"^(\d+(?:\.\d+)?)([hdwm])$")
TIMEOUT_S = 10  # проверка в фоне, команду не держит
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
    with models.urlopen(PYPI, timeout) as response:
        return releases(json.load(response))


def _remember(found):
    path = models.home() / "update.json"
    try:
        tmp = path.with_suffix(f".{os.getpid()}.tmp")  # запусков бывает несколько сразу
        tmp.write_text(json.dumps({"checked": time.time(), "latest": found}), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def period_seconds(text):
    """"12h", "3d", "2w", "1m" (30 дней) - в секунды, "0" - 0; иначе None."""
    text = str(text).strip().lower()
    if text == "0":
        return 0
    m = PERIOD.match(text)
    return float(m[1]) * UNITS[m[2]] if m else None


def cached():
    """(время проверки, последняя версия) из кэша; без кэша - (0, None)."""
    path = models.home() / "update.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return float(data["checked"]), data["latest"]
    except (OSError, ValueError, KeyError, TypeError):
        return 0, None


def refresh():
    """Последняя выпущенная версия с PyPI - в кэш; без сети - прежняя из кэша.

    Время проверки обновляется и без сети: следующая - через период, а не на каждом запуске.
    """
    try:
        versions = fetch_versions()
        found = max(versions, key=parse) if versions else None
    except Exception:  # нет сети, PyPI - не мешаем работе  # noqa: BLE001
        found = cached()[1]  # не забывать уже известную новую версию (#209)
    _remember(found)
    return found


def config_path():
    """Настройки bormotograf - рядом с настройками записи (record.json)."""
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "bormotograf" / "config.json"


def load_config():
    try:
        config = json.loads(config_path().read_text(encoding="utf-8"))
        return config if isinstance(config, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(config):
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def check_period():
    """Через сколько секунд проверять новую версию, 0 - не проверять."""
    if os.environ.get("BORMO_NO_UPDATE_CHECK"):
        return 0
    seconds = period_seconds(load_config().get("update_check_period", CHECK_PERIOD))
    return period_seconds(CHECK_PERIOD) if seconds is None else seconds  # испорченная - по умолчанию


def set_check_period(text):
    """bormo update --check-period 12h|3d|2w|1m|0: запомнить срок проверки."""
    if period_seconds(text) is None:
        print(f"--check-period: число и единица - 12h, 3d, 2w, 1m (месяц) или 0, а не {text!r}",
              file=sys.stderr)
        return 2
    text = text.strip().lower()
    config = load_config()
    config["update_check_period"] = text
    save_config(config)
    state = f"раз в {text}" if text != "0" else "выключена, обновить вручную: bormo update"
    print(f"проверка новой версии {state} ({config_path()})")
    return 0


def notify(current):
    """Напомнить о новой версии из кэша; устаревший кэш обновить в фоне.

    Возвращает поток проверки или None (для тестов).
    """
    period_s = check_period()
    if not period_s:
        return None
    checked, new = cached()
    thread = None
    if time.time() - checked >= period_s:
        thread = threading.Thread(target=refresh, name="update-check", daemon=True)
        thread.start()
    if not isinstance(new, str) or not parse(new) or not parse(current) or parse(new) <= parse(current):
        return thread
    print(f"# доступна bormotograf {new} (установлена {current}), что нового - {CHANGES}\n"
          f"# обновить: bormo update, не проверять: bormo update --check-period 0", file=sys.stderr, flush=True)
    return thread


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
    code = subprocess.run(command, stdin=subprocess.DEVNULL, env=_uv_env(uv), check=False).returncode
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
free = False
for _ in range(300):  # запускатель выходит следом за процессом
    try:
        if os.path.exists(exe):
            os.replace(exe, exe + ".check")
            os.replace(exe + ".check", exe)
        free = True
        break
    except OSError:
        time.sleep(0.1)
if not free:  # uv не смог бы заменить занятые файлы и оставил бы установку сломанной
    print(job["busy"], file=sys.stderr, flush=True)
    sys.exit(1)
code = subprocess.run(job["command"], stdin=subprocess.DEVNULL).returncode
print(job["fail"].format(code=code) if code else job["ok"], file=sys.stderr if code else sys.stdout, flush=True)
for after in (job.get("after") or []) if not code else []:  # подключения к агентам - новой версией
    try:
        subprocess.run(after, stdin=subprocess.DEVNULL, timeout=600)
    except Exception as e:
        print("подключения к агентам не обновлены (%s): bormo agents --update" % type(e).__name__,
              file=sys.stderr, flush=True)
sys.exit(code)
"""


def _base_python():
    """Python, на котором построено окружение bormotograf: uv его не трогает."""
    base = getattr(sys, "_base_executable", None)
    if base and Path(base).is_file() and Path(sys.prefix).resolve() not in Path(base).resolve().parents:
        return base
    return None


def _install_after_exit(uv, command, ok, fail, after=None):
    """Windows: запустить uv tool install после выхода bormo. False - не вышло."""
    python = _base_python()
    if not python:
        return False
    try:
        exe = Path(_uv_output(uv, "tool", "dir", "--bin").strip()) / "bormo.exe"
    except (OSError, subprocess.CalledProcessError):
        return False
    busy = (f"{PACKAGE} не обновлён: bormo ещё работает в другом окне (chat, live, record или mcp). "
            f"Закройте его и повторите bormo update")
    job = {"pid": os.getpid(), "exe": str(exe), "command": command, "ok": ok, "fail": fail, "busy": busy,
           "after": after}
    subprocess.Popen([python, "-I", "-c", HELPER, json.dumps(job)], env=_uv_env(uv),
                     stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=sys.stderr,
                     creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    return True


# Откат на старую версию (#176): копии скилла новее неё заменяет скилл из только что поставленного
# пакета. Делает это не поставленная версия (её `agents --update` более новых копий не трогает, а
# поправить её нельзя), а этот скрипт на Python окружения bormotograf, только стандартной
# библиотекой: пакет к этому времени уже старый.
DOWNGRADE = r"""
import importlib.util, json, os, shutil, sys, time
sys.stdout.reconfigure(encoding="utf-8")
job = json.loads(sys.argv[1])
skill = None
spec = importlib.util.find_spec(job["package"])
for folder in (spec.submodule_search_locations or []) if spec else []:
    if os.path.isfile(os.path.join(folder, "skill", "SKILL.md")):
        skill = os.path.join(folder, "skill", "SKILL.md")
        break
for where, path, version in job["copies"]:
    if skill is None:
        print("скилл %s: версия %s новее bormo %s, а в его пакете скилла нет - вернуть версию: bormo update"
              % (where, version, job["target"]), flush=True)
        continue
    try:
        os.makedirs(job["backups"], exist_ok=True)
        name = "SKILL-%s-%s.md" % (version, time.strftime("%Y%m%d-%H%M%S"))
        shutil.copy2(path, os.path.join(job["backups"], name))
        tmp = "%s.%d.tmp" % (path, os.getpid())
        shutil.copyfile(skill, tmp)
        os.replace(tmp, path)
        print("скилл %s: %s -> %s (прежний - %s)" % (where, version, job["target"],
                                                     os.path.join(job["backups_shown"], name)), flush=True)
    except OSError as e:
        print("скилл %s: не заменён: %s" % (where, e), flush=True)
"""


def _tool_python(uv):
    """Python окружения bormotograf, которое ставит uv tool install, или None."""
    try:
        folder = Path(_uv_output(uv, "tool", "dir").strip()) / PACKAGE
    except (OSError, subprocess.CalledProcessError):
        return None
    return str(folder / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python"))


def _downgrade_command(uv, target):
    """Откат: команда, которая после установки заменит копии скилла новее target, или None."""
    from . import agents

    copies = agents.newer_copies(target)
    python = _tool_python(uv) if copies else None
    if not python:
        return None
    backups = models.home() / "backups"
    job = {"package": PACKAGE, "target": target, "copies": copies, "backups": str(backups),
           "backups_shown": agents._short(backups)}
    return [python, "-I", "-c", DOWNGRADE, json.dumps(job, ensure_ascii=False)]


def _agents_command(uv):
    """bormo agents --update новой версии: после установки обновить подключения к агентам (#168)."""
    try:
        folder = Path(_uv_output(uv, "tool", "dir", "--bin").strip())
    except (OSError, subprocess.CalledProcessError):
        return None
    return [str(folder / ("bormo.exe" if sys.platform == "win32" else "bormo")), "agents", "--update"]


def run(current, wanted=None, agents=True):
    """bormo update [ВЕРСИЯ]: поставить последнюю или указанную версию; agents - и обновить
    подключения к агентам (скилл, плагин, расширения) командой новой версии."""
    try:
        versions = fetch_versions(FETCH_TIMEOUT_S)
    except Exception as e:  # любая ошибка сети или ответа - сообщение, а не трассировка  # noqa: BLE001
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
    # --refresh-package: список версий с PyPI заново, кэш uv может не знать новую - и у помощника,
    # который выходит вместе с bormo и закреплён точной версией (#156)
    command = [uv, "tool", "install", "--force", "--python", "3.13", "--refresh-package", PACKAGE,
               "--refresh-package", f"{PACKAGE}-native",
               f"{PACKAGE}[silero]=={target}" if silero else f"{PACKAGE}=={target}"]
    if silero:
        command += _torch_args(uv)
    ok = f"готово: {PACKAGE} {target}, что нового - {CHANGES}"
    fail = f"uv завершился с кодом {{code}}, команда: {' '.join(command)}"
    # откат: копии скилла запоминаются до установки - потом в пакете уже старый код
    downgrade = _downgrade_command(uv, target) if agents and parse(target) < parse(current) else None
    after = [command for command in (_agents_command(uv) if agents else None, downgrade) if command]
    if sys.platform == "win32" and _install_after_exit(uv, command, ok, fail, after):
        print(f"ставлю {PACKAGE} {target} после выхода этой команды, дождитесь строки \"готово\"",
              file=sys.stderr, flush=True)
        return 0
    print(f"ставлю {PACKAGE} {target}", file=sys.stderr, flush=True)
    code = subprocess.run(command, stdin=subprocess.DEVNULL, env=_uv_env(uv), check=False).returncode
    if code:
        print(fail.format(code=code), file=sys.stderr)
        return code
    print(ok, flush=True)  # до вывода подключений к агентам: они пишут сами, мимо буфера
    for step in after:
        _update_agents(step)
    return 0


def _update_agents(command):
    """Подключения к агентам - уже новой версией bormo: старая не знает её скилла."""
    try:
        subprocess.run(command, stdin=subprocess.DEVNULL, env={**os.environ, "BORMO_NO_UPDATE_CHECK": "1"},
                       timeout=600, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"подключения к агентам не обновлены ({type(e).__name__}): bormo agents --update", file=sys.stderr)
