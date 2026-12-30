"""Командная строка bormo в тестах: помощник под этим именем, со своими каталогами."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from bormotograf.core import helper

TIMEOUT_S = 60
VERSION = "1.2.3"


def clean_environment(env=None):
    """Окружение без переменных bormo того, кто запустил тесты, и с env."""
    return {**{k: v for k, v in os.environ.items() if not k.startswith("BORMO_") or k == "BORMO_NATIVE"}, **(env or {})}


def environment(folder, env=None, program="bormo", **known):
    """Окружение помощника, запущенного командой bormo: то же, что делает cli.py; свои каталоги - в folder.

    known - другие сведения о запущенном bormo: version, python, package, packages."""
    entry = {"version": VERSION, "program": str(program), "python": sys.executable, "pid": os.getpid(),
             "package": str(folder), "packages": str(folder), "library": None,
             **{name: str(value) for name, value in known.items()}}
    # без своих каталогов команда взяла бы настройки, фоновый процесс и модели пользователя
    own = {"BORMO_MODELS": str(Path(folder, "models")), "XDG_CONFIG_HOME": str(Path(folder, "config")),
           "BORMO_NO_UPDATE_CHECK": "1"}
    return {**own, **clean_environment(env), "BORMO_ENTRY": json.dumps(entry)}


def bormo(*argv, env=None, program="bormo", **known):
    """Запуск помощника командой bormo до конца; known - как у environment."""
    # stop находит все процессы bormo пользователя, а не только тестовые: остановил бы и настоящий
    assert argv[:1] != ("stop",) or "--help" in argv, "bormo stop в тестах не запускать"
    with tempfile.TemporaryDirectory() as folder:
        return subprocess.run(["bormo", *argv], executable=str(helper.required()), stdin=subprocess.DEVNULL,
                              env=environment(folder, env, program, **known), capture_output=True, text=True,
                              encoding="utf-8", timeout=TIMEOUT_S, check=False)


def run(*argv, env=None):
    """(код выхода, stdout, stderr) команды bormo."""
    done = bormo(*argv, env=env)
    return done.returncode, done.stdout, done.stderr
