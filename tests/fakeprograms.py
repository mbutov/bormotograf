"""Подменные чужие программы в PATH: отвечают заданным и запоминают, с чем их запустили."""

import json
import os
import sys
import tempfile
from pathlib import Path

from commandline import bormo

# ответ - по первым словам командной строки, самым длинным из известных
PROGRAM = """import json, os, pathlib, sys
here = pathlib.Path(__file__)
known = json.loads(here.with_suffix(".json").read_text(encoding="utf-8"))
with open(here.parent / "calls.txt", "a", encoding="utf-8") as calls:
    calls.write(json.dumps([dict(os.environ), here.stem, *sys.argv[1:]]) + "\\n")
line = " ".join(sys.argv[1:])
fitting = [start for start in known["answers"] if line.startswith(start)]
sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")
print(known["answers"][max(fitting, key=len)] if fitting else "")
print(known["said"], file=sys.stderr)
sys.exit(known["code"] if line.startswith(known["failing"]) else 0)
"""


class Machine:
    """Чужая машина для команд bormo: свой домашний каталог, а в PATH - только подменные программы."""

    def __init__(self, test):
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        self.test = test
        self.home = Path(tmp.name).resolve() / "home"
        self.bin = self.home.parent / "bin"
        self.models = self.home / "m"
        for folder in (self.models, self.bin):
            folder.mkdir(parents=True)
        self.env = {"HOME": str(self.home), "USERPROFILE": str(self.home), "PATH": str(self.bin),
                    "APPDATA": str(self.home / "AppData" / "Roaming"), "XDG_CONFIG_HOME": "",
                    "CLAUDE_CONFIG_DIR": "", "CODEX_HOME": "", "BORMO_MODELS": str(self.models)}
        self.known = {"program": self.home / "bormo"}  # сведения о запущенном bormo: commandline.bormo

    def __call__(self, *argv, **env):
        return bormo(*argv, env={**self.env, **env}, **self.known)

    def lines(self, *argv, **env):
        """Строки stdout команды, которая обязана выполниться."""
        done = self(*argv, **env)
        self.test.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.splitlines()

    def add(self, name, answers=None, code=0, failing="", said="", folder=None):
        """Программа name: answers - {начало её аргументов: ответ}, said - stderr; code - код выхода, когда
        аргументы начинаются с failing."""
        folder = folder or self.bin
        folder.mkdir(parents=True, exist_ok=True)
        script = folder / f"{name}.py"
        script.write_text(PROGRAM, encoding="utf-8")
        script.with_suffix(".json").write_text(
            json.dumps({"answers": answers or {}, "code": code, "failing": failing, "said": said}), encoding="utf-8")
        program = folder / (f"{name}.cmd" if os.name == "nt" else name)
        line = (f'@"{sys.executable}" "{script}" %*\n' if os.name == "nt" else
                f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
        program.write_text(line, encoding="utf-8")
        program.chmod(0o755)
        return program

    def calls(self, name, folder=None):
        """Аргументы запусков программы name."""
        return [args for _, args in self.started(name, folder)]

    def started(self, name, folder=None):
        """Запуски программы name: (окружение, аргументы)."""
        log = (folder or self.bin) / "calls.txt"
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return [(env, args) for env, program, *args in map(json.loads, lines) if program == name]

    def application(self, name):
        """Каталог настроек приложения name."""
        if sys.platform == "darwin":
            return self.home / "Library" / "Application Support" / name
        if sys.platform == "win32":
            return self.home / "AppData" / "Roaming" / name
        return self.home / ".config" / name

    def write(self, path, text):
        """Файл в домашнем каталоге."""
        path = self.home / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def backups(self, pattern):
        return sorted((self.models / "backups").glob(pattern))
