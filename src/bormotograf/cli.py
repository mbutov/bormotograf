"""Точка входа bormo: найти помощника и передать ему командную строку (#236).

Разбор ключей, справка, man и часть команд - в помощнике (native/bormotograf/src/cli),
остальные команды он запускает на Python (handlers.py). Под именем bormo он - сама команда.
"""

import json
import os
import subprocess
import sys

from . import installed_version
from .core import helper

ENTRY = "BORMO_ENTRY"  # для помощника: версия и программа bormo, Python с этим пакетом


def main():
    command = ["bormo", *sys.argv[1:]]
    program = str(helper.required())
    entry = {"version": installed_version(), "program": os.path.abspath(sys.argv[0]), "python": sys.executable,
             "pid": os.getpid()}
    env = {**os.environ, ENTRY: json.dumps(entry)}
    if sys.platform != "win32":  # помощник - вместо этого процесса: тот же номер, сигналы - прямо ему
        os.execve(program, command, env)
    sys.exit(_wait(subprocess.Popen(command, executable=program, env=env)))


def _wait(process):
    """Код выхода помощника; Ctrl+C - ему, а этот процесс ждёт, пока он закончит."""
    while True:
        try:
            return process.wait()
        except KeyboardInterrupt:
            continue


if __name__ == "__main__":
    main()
