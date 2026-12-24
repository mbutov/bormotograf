"""Связка целиком: настоящие сторож, рабочий процесс, процессы захвата и клиенты chat и say.

Устройства и модели подменены (bormotograf.core.testing): микрофон - файл со вспышками
речи, распознавание - "фраза N", воспроизведение - без звука. Главные ошибки
ревью (#2, #3, #4, #6) сидели на стыках процессов, которые модульные тесты обходят.
"""

import itertools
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
from tests.test_hub import bursts

LINE = re.compile(r"^\[(\d\d:\d\d:\d\d)\] (.+)$")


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
        np.repeat(signal_16k, 3).astype(np.float32).tofile(sound / "mic.f32")
        self.sound = sound
        self.env = {**os.environ, "BORMO_MODELS": str(home), "XDG_RUNTIME_DIR": str(runtime),
                    "TMPDIR": str(self.tmp), "TEMP": str(self.tmp), "TMP": str(self.tmp),
                    "BORMO_TEST_AUDIO": str(sound), "BORMO_TEST_MODELS": "1", "BORMO_NO_UPDATE_CHECK": "1",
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
        import json

        return json.loads((self.home / "server.json").read_text(encoding="utf-8"))["pid"]

    def test_chat_say_restart_stop(self):
        chat = subprocess.Popen([sys.executable, "-m", "bormotograf.cli", "chat"], env=self.env, text=True,
                                encoding="utf-8", stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.addCleanup(chat.stdout.close)
        self.addCleanup(chat.kill)
        got = self.lines(chat)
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
