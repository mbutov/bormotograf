"""Связка целиком: настоящие сторож, рабочий процесс, процессы захвата и клиенты chat и say.

Устройства и модели подменены (fakedevices.py, bormotograf.core.testing): микрофон - файл
со вспышками речи, распознавание - "фраза N", воспроизведение - без звука. Главные ошибки
ревью (#2, #3, #4, #6) сидели на стыках процессов, которые модульные тесты обходят.
"""

import itertools
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import numpy as np

from bormotograf.core import models
from bormotograf.system import native, procs
from tests import fakedevices
from tests.test_hub import bursts

LINE = re.compile(r"^\[(\d\d:\d\d:\d\d)\] (.+)$")


@unittest.skipUnless(native.path() and fakedevices.supported([native.path()]), "нет помощника bormotograf")
class ChainTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="bormo-chain-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        home, runtime, sound = self.tmp / "home", self.tmp / "run", self.tmp / "audio"
        for path in (home, runtime, sound):
            path.mkdir()
        shutil.copy(models.vad(), home / models.VAD)  # детектор речи настоящий, без новой загрузки
        # микрофон: вспышка "речи" каждые 2 с, 60 с, в частоте захвата 48 кГц
        signal_16k = bursts(list(np.arange(1.0, 59.0, 2.0)), 60.0)
        self.devices = fakedevices.FakeDevices([("out", "Динамики")], [("mic", "Гарнитура")], directory=sound)
        self.devices.sound("mic", np.repeat(signal_16k, 3))
        self.sound = sound
        self.env = {**os.environ, "BORMO_MODELS": str(home), "XDG_RUNTIME_DIR": str(runtime),
                    "TMPDIR": str(self.tmp), "TEMP": str(self.tmp), "TMP": str(self.tmp),
                    "BORMO_TEST_AUDIO": str(sound), **self.devices.env, "XDG_CONFIG_HOME": str(home),
                    "BORMO_TEST_MODELS": "1", "BORMO_NO_UPDATE_CHECK": "1",
                    "PYTHONPATH": os.pathsep.join(sys.path)}
        for name in ("BORMO_MIC", "BORMO_SPEAKER", "BORMO_ASR", "BORMO_NO_SERVER"):
            self.env.pop(name, None)
        self.home = home
        self.addCleanup(self.bormo, "serve", "--stop")

    def bormo(self, *args, timeout=60):
        return subprocess.run([sys.executable, "-m", "bormotograf.cli", *args], env=self.env, timeout=timeout,
                              capture_output=True, text=True, encoding="utf-8", check=False)

    def lines(self, proc):
        got = queue.Queue()

        def read():
            for line in proc.stdout:
                got.put(line.rstrip("\n"))
            got.put(None)

        threading.Thread(target=read, daemon=True).start()
        return got

    def collect(self, got, until, timeout):
        """Строки chat, пока until(собранные) не станет истинным или не выйдет время."""
        lines, deadline = [], time.time() + timeout
        while not until(lines) and time.time() < deadline:
            try:
                line = got.get(timeout=0.5)
            except queue.Empty:
                continue
            if line is None:
                break
            if LINE.match(line):
                lines.append(line)
        return lines

    def worker_pid(self):
        return json.loads((self.home / "server.json").read_text(encoding="utf-8"))["pid"]

    def chat(self, stderr=subprocess.DEVNULL):
        chat = subprocess.Popen([sys.executable, "-m", "bormotograf.cli", "chat"], env=self.env, text=True,
                                encoding="utf-8", stdout=subprocess.PIPE, stderr=stderr)
        self.addCleanup(chat.stdout.close)
        self.addCleanup(chat.kill)
        return chat, self.lines(chat)

    def captures(self):
        """Процессы захвата этого теста: журналы - в его каталоге."""
        return [pid for pid, _, _, line in procs.processes() if " capture " in line and str(self.tmp) in line]

    def journals(self):
        return list(self.tmp.rglob("info.json"))

    def wait_until(self, check, timeout, message):
        deadline = time.time() + timeout
        while not check():
            self.assertLess(time.time(), deadline, message)
            time.sleep(0.2)

    def test_microphone_not_left_without_owner(self):
        """Сторож снят - захват закрывает микрофон сам; chat остановлен - звука разговора нет."""
        chat, got = self.chat()
        self.assertTrue(self.collect(got, lambda lines: len(lines) >= 1, 90), "chat не получил фраз")
        self.assertEqual(len(self.captures()), 1)
        self.assertEqual(len(self.journals()), 1)
        chat.kill()
        self.wait_until(lambda: not self.journals() and not self.captures(), 15, "после chat захват или журнал остался")

        self.chat()
        self.wait_until(self.captures, 60, "захват не начался")
        supervisor = json.loads((self.home / "supervisor.json").read_text(encoding="utf-8"))["pid"]
        os.kill(supervisor, signal.SIGTERM if sys.platform == "win32" else signal.SIGKILL)
        old = self.captures()
        self.wait_until(lambda: not set(old) & set(self.captures()), 5, "микрофон остался открытым без сторожа")

    def test_failed_microphone_is_told(self):
        self.devices.inputs[0]["fail_after"] = 2
        self.devices.write()
        chat = subprocess.run([sys.executable, "-m", "bormotograf.cli", "chat"], env=self.env, timeout=90,
                              capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertNotEqual(chat.returncode, 0)
        self.assertIn("устройство отказало: Гарнитура", chat.stderr)

    def test_chat_say_restart_stop(self):
        chat, got = self.chat()
        first = self.collect(got, lambda lines: len(lines) >= 2, 90)
        self.assertGreaterEqual(len(first), 2, "chat не получил фраз с подменного микрофона")
        self.assertTrue(all(LINE.match(x)[2].startswith("фраза ") for x in first), first)

        answer = self.bormo("say", "проверка связки")
        self.assertEqual(answer.returncode, 0, answer.stderr)
        self.assertIn("проверка связки", (self.sound / "played.txt").read_text(encoding="utf-8"))

        # рабочий процесс упал: сторож поднимает новый, chat переподключается без потерь и повторов
        old = self.worker_pid()
        os.kill(old, signal.SIGTERM if sys.platform == "win32" else signal.SIGKILL)
        after = self.collect(got, lambda lines: len(lines) >= 3, 90)
        self.assertGreaterEqual(len(after), 3, "после падения рабочего процесса фразы не идут")
        self.assertNotEqual(self.worker_pid(), old)
        stamps = [LINE.match(x)[1] for x in first + after]
        self.assertEqual(len(stamps), len(set(stamps)), f"фразы повторились: {first + after}")
        self.assertEqual(stamps, sorted(stamps))
        # без потерь: вспышки идут каждые 2 с, пропущенная фраза - разрыв в 4 с (#163)
        seconds = [int(h) * 3600 + int(m) * 60 + int(s) for h, m, s in (x.split(":") for x in stamps)]
        gaps = [b - a for a, b in itertools.pairwise(seconds)]
        self.assertLessEqual(max(gaps), 3, f"фраза потерялась: {first + after}")

        stopped = self.bormo("serve", "--stop")
        self.assertEqual(stopped.returncode, 0, stopped.stderr)
        chat.wait(30)  # фоновый процесс остановлен - chat выходит, а не поднимает его заново
        self.assertIsNotNone(chat.returncode)


if __name__ == "__main__":
    unittest.main()
