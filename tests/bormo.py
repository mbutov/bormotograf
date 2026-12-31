"""Команды bormo целиком: настоящие, на подменных устройствах и моделях, в своём каталоге."""

import json
import os
import subprocess
import sys

import numpy as np

from tests import fakedevices, fakemodels, processtable
from tests.daemon import R, temporary, until

# BORMO_BIN - другая программа bormo, например без Python (tests/standalone.py)
COMMAND = [os.environ["BORMO_BIN"]] if os.environ.get("BORMO_BIN") else [sys.executable, "-m", "bormotograf.cli"]
OWN_VARIABLES = ("BORMO_MIC", "BORMO_SPEAKER", "BORMO_ASR", "BORMO_MIC_GAIN", "BORMO_NO_SERVER")


class Bormo:
    """bormo теста test: гарнитура, выходы "Динамики" и "HDMI"; mic и out - звук микрофона и динамиков, 16 кГц.

    Общий фоновый процесс, если команды его запустили, остановится вместе с тестом.
    """

    def __init__(self, test, mic=None, out=None, command=None, **env):
        self.test = test
        self.command = command or COMMAND
        self.tmp = temporary(test)
        self.home, runtime, sound = (self.tmp / name for name in ("home", "run", "audio"))
        for path in (self.home, runtime, sound):
            path.mkdir()
        inputs = [("mic", "Гарнитура"), ("out", "Динамики", {"loopback": True})]
        self.devices = fakedevices.FakeDevices([("out", "Динамики"), ("hdmi", "HDMI")], inputs, directory=sound).write()
        for name, sound in (("mic", mic), ("out", out)):
            if sound is not None:
                self.devices.sound(name, np.repeat(sound, fakedevices.FILE_RATE // R))
        self.env = {**os.environ, "BORMO_MODELS": str(self.home), "XDG_CONFIG_HOME": str(self.home),
                    "XDG_RUNTIME_DIR": str(runtime), "TMPDIR": str(self.tmp), "TEMP": str(self.tmp),
                    "TMP": str(self.tmp), **self.devices.env, **fakemodels.env(), "BORMO_NO_UPDATE_CHECK": "1",
                    "PYTHONPATH": os.pathsep.join(sys.path)}
        for name in OWN_VARIABLES:
            self.env.pop(name, None)
        self.env.update(env)
        test.addCleanup(self, "serve", "--stop")

    def __call__(self, *args, stdin="", timeout=90, **env):
        """Выполнить команду до конца."""
        return subprocess.run([*self.command, *args], env={**self.env, **env}, timeout=timeout, input=stdin,
                              capture_output=True, encoding="utf-8", check=False)

    def ok(self, *args, **options):
        """stdout команды, которая обязана выполниться."""
        done = self(*args, **options)
        self.test.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def start(self, *args, **options):
        """Запустить команду и не ждать её."""
        process = subprocess.Popen([*self.command, *args], env=self.env, encoding="utf-8", stdin=subprocess.DEVNULL,
                                   **{"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, **options})
        self.test.addCleanup(process.wait)
        for stream in filter(None, (process.stdout, process.stderr)):
            self.test.addCleanup(stream.close)
        self.test.addCleanup(process.kill)
        return process

    @property
    def server(self):
        """Адрес, ключ и версия общего процесса."""
        return json.loads((self.home / "server.json").read_text(encoding="utf-8"))

    def has_server(self):
        return (self.home / "server.json").exists()

    def played(self, output="out"):
        """Сколько отсчётов сыграно на выходе."""
        return len(self.devices.played(output))

    def helpers(self, *names):
        """{pid: командная строка} процессов помощника этого теста; names - только эти его команды.

        host в macOS - обёртка: она ждёт такую же команду, запущенную от имени приложения."""
        names = names or ("serve", "capture", "ear", "answer", "play", "supervise")
        return {pid: line for pid, *_, line in processtable.processes()
                if any(f" {name} " in line.split(" -- ")[0] for name in names) and " host -- " not in line
                and str(self.tmp) in line}

    def assert_nothing_left(self, seconds=15):
        until(lambda: not self.helpers(), seconds, self.helpers)
        self.test.assertFalse(self.has_server())
