"""Настоящий сторож фонового процесса с рабочим процессом из теста."""

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

from bormotograf.system import native


class Supervised:
    """`bormotograf supervise` в своём каталоге; рабочий процесс - код на Python."""

    def __init__(self, case):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        case.addCleanup(tmp.cleanup)
        self.case, self.home = case, Path(tmp.name)
        self.journals = self.home / "journal"
        self.journals.mkdir()
        self.proc = None

    def start(self, code, *args, ping_s=0.1, start_s=120.0):
        """Запустить и дождаться supervisor.json (или выхода)."""
        command = [str(native.path()), "supervise", "--home", str(self.home), "--journals", str(self.journals),
                   "--ping-s", str(ping_s), "--start-s", str(start_s), "--", sys.executable, "-c", code,
                   *map(str, args)]
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path), "PYTHONIOENCODING": "utf-8",
               "BORMO_MODELS": str(self.home)}
        with open(self.home / "log", "ab") as log:
            self.proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env)
        self.case.addCleanup(self.proc.wait)
        self.case.addCleanup(self.proc.kill)
        deadline = time.time() + 20
        while not (self.home / "supervisor.json").exists() and self.proc.poll() is None and time.time() < deadline:
            time.sleep(0.02)

    def wait(self, timeout=30):
        return self.proc.wait(timeout)

    def log(self):
        return (self.home / "log").read_text(encoding="utf-8").replace("\r\n", "\n")

    def address(self, key=None):
        """Переменная, по которой supervisor.call находит этого сторожа."""
        info = json.loads((self.home / "supervisor.json").read_text(encoding="utf-8"))
        return mock.patch.dict(os.environ, {"BORMO_SUPERVISOR": f"{info['port']}:{key or info['key']}"})
