"""uv: где он, как его вызвать, пакеты для Silero.

Нужен обновлению (`bormo update` ставит пакет через `uv tool install`) и
синтезу: torch и ruaccent (ударения) для Silero ставятся при первом
`bormo say --engine silero`.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

from ..core import programs

PYTORCH_CPU = "https://download.pytorch.org/whl/cpu"


def find_uv():
    """Путь к uv: из PATH или из обычных мест установки (~/.local/bin, ~/.cargo/bin); нет - None."""
    found = programs.which("uv")
    if found:
        return found
    name = "uv.exe" if sys.platform == "win32" else "uv"
    for folder in (Path.home() / ".local" / "bin", Path.home() / ".cargo" / "bin"):
        if (folder / name).is_file():
            return str(folder / name)
    return None


def uv_output(uv, *args):
    """Вывод `uv args...`; код не 0 - CalledProcessError."""
    return subprocess.run([uv, *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", check=True).stdout


def uv_env(uv):
    """Сертификаты системы: за прокси компании PyPI открывается только с ними."""
    env = {**os.environ, "BORMO_NO_UPDATE_CHECK": "1"}
    if "UV_SYSTEM_CERTS" in env or "UV_NATIVE_TLS" in env:
        return env
    try:
        modern = "--system-certs" in uv_output(uv, "help")
    except (OSError, subprocess.CalledProcessError):
        modern = True
    env["UV_SYSTEM_CERTS" if modern else "UV_NATIVE_TLS"] = "1"
    return env


def torch_installed():
    """torch есть в окружении bormotograf (стоит Silero)."""
    import importlib.util

    return importlib.util.find_spec("torch") is not None


def torch_args():
    """torch для процессора: сборка под видеокарту весит несколько гигабайт.

    Индекс PyTorch, а не `--torch-backend cpu`: на `uv tool install` тот выводит
    предупреждение "experimental" при каждом обновлении. Пакеты выбираются те же."""
    return ["--index", PYTORCH_CPU, "--index-strategy", "unsafe-best-match"]


def silero_requirements():
    """Пакеты дополнения [silero] из метаданных bormotograf: версии - как в pyproject.toml."""
    from importlib.metadata import requires

    return [r.split(";")[0].strip() for r in requires("bormotograf") or () if _in_extra(r, "silero")]


def missing_silero():
    """Пакеты Silero, которых нет в окружении: ruaccent мог не стоять при torch от прежней версии."""
    import importlib.util

    return [r for r in silero_requirements() if importlib.util.find_spec(_module_name(r)) is None]


def ensure_silero():
    """torch и ruaccent для Silero - при первом `say --engine silero`: в окружение bormotograf
    добавляются только новые пакеты, сама утилита не переставляется (в Windows
    её файлы заняты). `bormo update` потом сохраняет их."""
    missing = missing_silero()
    if not missing:
        return
    uv = find_uv()
    if not uv:
        raise SystemExit(f"для Silero нужны {', '.join(missing)}: "
                         f"{sys.executable} -m pip install {' '.join(missing)} --extra-index-url {PYTORCH_CPU}")
    if any(_module_name(r) == "torch" for r in missing):
        print("для Silero ставлю torch, один раз: скачать около 200 МБ, на диске около 800 МБ",
              file=sys.stderr, flush=True)
    command = [uv, "pip", "install", "--python", sys.executable, *missing, *torch_args()]
    code = subprocess.run(command, stdin=subprocess.DEVNULL, env=uv_env(uv), check=False).returncode
    import importlib

    importlib.invalidate_caches()
    if code or missing_silero():
        raise SystemExit(f"не удалось поставить пакеты Silero (код {code}), команда: {' '.join(command)}")


def _in_extra(requirement, extra):
    """Требование из дополнения extra: 'torch; extra == "silero"'."""
    marker = requirement.partition(";")[2].replace("'", '"').replace(" ", "")
    return f'extra=="{extra}"' in marker


def _module_name(requirement):
    """Имя модуля пакета из требования: "ruaccent>=2,<3" - ruaccent."""
    return re.match(r"[A-Za-z0-9_.-]+", requirement).group(0).replace("-", "_").lower()
