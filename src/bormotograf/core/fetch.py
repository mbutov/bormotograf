"""Скачивание: сеть и общий кэш Hugging Face - у помощника bormotograf (native/.../fetch), здесь -
его запуск, ход загрузки в stderr и переменные окружения (#235).

Кэш, зеркало и работа без сети задаются теми же переменными, что у huggingface_hub: HF_HOME,
HF_HUB_CACHE, HF_ENDPOINT, HF_HUB_OFFLINE, HF_HUB_DISABLE_SYMLINKS.
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path

from . import helper

STALL_S = 60  # столько ждать очередного байта: зависшее соединение не держит команду вечно
YES = ("1", "on", "yes", "true")


def offline():
    """HF_HUB_OFFLINE=1: не обращаться к сети ни за чем, брать только скачанное."""
    return any(os.environ.get(name, "").lower() in YES for name in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE"))


def hub_cache():
    """Общий кэш моделей Hugging Face."""
    cache = os.environ.get("HF_HUB_CACHE") or os.environ.get("HUGGINGFACE_HUB_CACHE")
    if not cache:
        base = os.environ.get("XDG_CACHE_HOME") or os.path.join("~", ".cache")
        cache = os.path.join(os.environ.get("HF_HOME") or os.path.join(base, "huggingface"), "hub")
    return Path(os.path.expandvars(os.path.expanduser(cache)))


def hub_snapshot(repo, revision):
    """Каталог коммита репозитория в общем кэше; скачан ли он, не проверяется."""
    return hub_cache() / f"models--{repo.replace('/', '--')}" / "snapshots" / revision


def hub(repo, revision, files, legacy=None):
    """Скачать файлы репозитория в общий кэш; OSError - не вышло. Возвращает число файлов, взятых из
    legacy - файла или каталога модели, скачанной прежними версиями: совпавшие по сумме не скачиваются."""
    args = ["hub", "--repo", repo, "--revision", revision, "--cache", str(hub_cache().absolute())]
    if os.environ.get("HF_ENDPOINT"):
        args += ["--endpoint", os.environ["HF_ENDPOINT"]]
    if legacy is not None:
        args += ["--legacy", str(legacy)]
    return _run([*args, "--timeout", str(STALL_S), *files])


def file(url, target, sha256=None, timeout=STALL_S):
    """Скачать url в target с ходом загрузки; sha256 - сверить. OSError - не вышло."""
    _run(["fetch", "--url", url, "--to", str(target), "--timeout", str(timeout),
          *(["--sha256", sha256] if sha256 else [])])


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


def _run(args):
    """Помощник с командой загрузки; число файлов, взятых из прежнего каталога."""
    imported = 0
    shown = Progress()
    with subprocess.Popen([str(helper.required()), *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env=_environment()) as process:
        errors = []
        reader = threading.Thread(target=lambda: errors.append(process.stderr.read()), daemon=True)
        reader.start()
        try:
            for line in process.stdout:
                event = json.loads(line)
                if "done" in event:
                    shown.show(event["done"], event["total"])
                elif event.get("waiting"):
                    print("# эту модель уже скачивает другая программа, жду её", file=sys.stderr, flush=True)
                imported = event.get("imported", imported)
        except BaseException:  # прервана команда: помощник не должен скачивать дальше
            process.kill()
            raise
        code = process.wait()
        reader.join()
    shown.finish()
    if code:
        raise OSError(helper.error(b"".join(errors), code))
    return imported


class Progress:
    """Ход загрузки в stderr: в терминале - на месте, агенту и в журнал фонового процесса - строкой
    на каждые 10%. О мелких файлах не пишет: они скачиваются мгновенно."""

    def __init__(self):
        self.terminal = sys.stderr.isatty()
        self.tenth = 0
        self.started = False

    def show(self, done, total):
        if total < 1 << 20:
            return
        text = f"  {done >> 20} / {total >> 20} МБ"
        if self.terminal:
            print(f"\r{text}", end="", file=sys.stderr, flush=True)
        elif done * 10 // total > self.tenth:
            self.tenth = done * 10 // total
            print(text, file=sys.stderr, flush=True)
        self.started = True

    def finish(self):
        if self.started and self.terminal:
            print(file=sys.stderr)
