"""Командная строка bormo в тестах: ключи разбирает помощник, обработчик команды - в этом процессе.

Помощник запускает обработчики модулем bormotograf.handlers, а здесь вместо него - подменённый, который
печатает, что ему передали: сам обработчик тест вызывает у себя, с подменёнными сетью, звуком и моделями.
"""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

from bormotograf import handlers
from bormotograf.core import helper

SHOW = "import json, sys\nprint(json.dumps(sys.argv[1:]))\n"
TIMEOUT_S = 60
VERSION = "1.2.3"


class Stream(io.StringIO):
    def reconfigure(self, **kwargs):  # обработчики в Windows переводят потоки в UTF-8
        pass


def clean_environment(env=None):
    """Окружение без переменных bormo того, кто запустил тесты, и с env."""
    return {**{k: v for k, v in os.environ.items() if not k.startswith("BORMO_") or k == "BORMO_NATIVE"}, **(env or {})}


def bormo(*argv, env=None, program="bormo", **known):
    """Запуск помощника командой bormo: то же, что делает cli.py, с подменёнными обработчиками.

    known - другие сведения о запущенном bormo: version, python, package, packages."""
    # stop находит все процессы bormo пользователя, а не только тестовые: остановил бы и настоящий
    assert argv[:1] != ("stop",) or "--help" in argv, "bormo stop в тестах не запускать"
    with tempfile.TemporaryDirectory() as folder:
        package = Path(folder, "bormotograf")
        package.mkdir()
        (package / "__init__.py").touch()
        (package / "handlers.py").write_text(SHOW, encoding="utf-8")
        entry = {"version": VERSION, "program": str(program), "python": sys.executable, "pid": os.getpid(),
                 "package": str(package), "packages": folder, "library": None,
                 **{name: str(value) for name, value in known.items()}}
        # без своих каталогов команда взяла бы настройки, фоновый процесс и модели пользователя
        own = {"BORMO_MODELS": str(Path(folder, "models")), "XDG_CONFIG_HOME": str(Path(folder, "config")),
               "BORMO_NO_UPDATE_CHECK": "1"}
        environment = {**own, **clean_environment(env), "PYTHONPATH": folder,
                       "BORMO_ENTRY": json.dumps(entry)}
        return subprocess.run(["bormo", *argv], executable=str(helper.required()), env=environment,
                              capture_output=True, text=True, encoding="utf-8", timeout=TIMEOUT_S, check=False)


def parsed(*argv, env=None):
    """Что помощник передаёт обработчику: команда, значения ключей, строка для журнала ошибок."""
    done = bormo(*argv, env=env)
    assert done.returncode == 0, done.stderr
    return passed(done.stdout)


def passed(shown):
    """То же из вывода подменённого обработчика."""
    command, request = json.loads(shown)
    request = json.loads(request)
    return command, request["values"], request["recorded"]


def run(*argv, env=None, stdin=""):
    """(код выхода, stdout, stderr) команды bormo."""
    done = bormo(*argv, env=env)
    if done.returncode or not done.stdout.startswith("["):  # отказ или команда самого помощника
        return done.returncode, done.stdout, done.stderr
    command, values, _ = passed(done.stdout)
    out, err = Stream(), Stream()
    variables = clean_environment(env)
    with mock.patch.dict(os.environ, variables, clear=True), mock.patch("sys.stdin", Stream(stdin)), \
            contextlib.redirect_stdout(out), \
            contextlib.redirect_stderr(err):
        try:
            code = handlers.run(command, values) or 0
        except SystemExit as e:
            code = e.code
    return code, out.getvalue(), err.getvalue()
