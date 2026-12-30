"""Скачивание: сеть, модели и общий кэш Hugging Face - у помощника (native/.../fetch и models),
здесь - его запуск (#235). Ход загрузки он пишет в stderr сам.
"""

import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from . import helper

STALL_S = 60  # столько ждать очередного байта: зависшее соединение не держит команду вечно


def model(kind, *name):
    """Ответ команды `model`: файлы модели, недостающие - скачаны; None - взять неоткуда.

    OSError - не вышло скачать, SystemExit - просьбу не выполнить."""
    return _run("model", "--timeout", str(STALL_S), kind, *name)


def file(url, target, sha256=None, timeout=STALL_S):
    """Скачать url в target; sha256 - сверить. OSError - не вышло."""
    _run("fetch", "--url", url, "--to", str(target), "--timeout", str(timeout),
         *(("--sha256", sha256) if sha256 else ()))


def json_from(url, timeout):
    """Ответ url, разобранный как JSON."""
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "answer.json"
        file(url, target, timeout=timeout)
        return json.loads(target.read_text(encoding="utf-8"))


def _environment():
    """Окружение помощника: прокси из настроек Windows и macOS - переменными, сам он их не читает."""
    env = dict(os.environ)
    for scheme, proxy in urllib.request.getproxies().items():
        name = f"{scheme}_proxy"
        if scheme in ("http", "https", "all") and name not in env and name.upper() not in env:
            env[name] = proxy
    return env


def _run(*args):
    """Ответ команды помощника, скачивающей что-нибудь."""
    sys.stderr.flush()  # помощник пишет в тот же поток
    with subprocess.Popen([str(helper.required()), *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          env=_environment()) as process:
        try:
            answer = process.stdout.read()
        except BaseException:  # прервана команда: помощник не должен скачивать дальше
            process.kill()
            raise
    if not answer:  # причина, если она есть, уже в stderr
        raise SystemExit(helper.error(b"", process.returncode))
    answer = json.loads(answer)
    if process.returncode:
        raise (OSError if answer["download"] else SystemExit)(answer["failed"])
    return answer
