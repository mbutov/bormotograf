"""Захват звука помощником (`bormotograf capture`, #235): журнал, который он пишет, читает journalreader.py.

Устройства подменены (fakedevices.py), ssh - программой, которая отдаёт блоки `listen`.
"""

import contextlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from bormotograf.core import helper
from tests import fakedevices, journalreader, journalwriter, processtable

RATE = journalreader.CAPTURE_RATE
# вместо ssh: 2 с звука "той машины", часы которой отстают на час; посреди - сеть зависла на 1 с
FAR_CLOCK_S = 3600
FAKE_SSH = f"""
import struct, sys, time
out, start = sys.stdout.buffer, time.time()
for i in range(100):
    if i == 50:
        time.sleep(1)
    end = start + (i + 1) * 0.02
    time.sleep(max(end - time.time(), 0))
    out.write(struct.pack("<dI", end - {FAR_CLOCK_S}, 640) + struct.pack("<h", 1000 + i) * 320)
    out.flush()
if sys.argv[1] == "break":
    print("Connection reset by peer", file=sys.stderr)
    sys.exit(255)
sys.stdin.read()
"""


def wait_for(check, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return False


@unittest.skipUnless(helper.path() and fakedevices.supported([helper.path()]), "нет помощника bormotograf")
class CaptureTest(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp(prefix="bormo-capture-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        self.path = tmp / "journal"
        self.devices = fakedevices.FakeDevices(
            [("headset", "Гарнитура")],
            [("mic", "Гарнитура"), ("headset.monitor", "Monitor of Гарнитура", {"loopback": True}),
             ("weak", "Слабая", {"fail_after": 0.5})])
        self.devices.write()
        self.addCleanup(self.devices.cleanup)
        # свой каталог настроек: устройства, запомненные на этой машине, среди подменённых не найдутся
        env = mock.patch.dict(os.environ, {**self.devices.env, "XDG_CONFIG_HOME": str(tmp), "BORMO_MODELS": str(tmp)})
        env.start()
        self.addCleanup(env.stop)
        for name in ("BORMO_MIC", "BORMO_SPEAKER"):
            os.environ.pop(name, None)

    @contextlib.contextmanager
    def capture(self, name, *source):
        """Процесс захвата источника source; закрытый stdin - сигнал закончить."""
        command = [str(helper.path()), "capture", "--journal", str(self.path), "--name", name, *source]
        with subprocess.Popen(command, stdin=subprocess.PIPE) as started:
            yield started
            started.stdin.close()
            started.wait(10)

    def device(self, name):
        return self.capture(name, "mic", "--device", name, "--rate", str(RATE))

    def read(self, count):
        """Первые count сэмплов журнала."""
        reader = journalreader.Reader(self.path)
        got = []
        self.assertTrue(wait_for(lambda: got.append(reader.read(RATE)) or sum(map(len, got)) >= count),
                        reader.error() or "звука в журнале нет")
        return np.concatenate(got)[:count], reader

    def test_microphone_and_output(self):
        """Звук входа и выхода - в журнале без изменений, имя и время - как у источника."""
        for device, more in (("mic", ()), ("headset.monitor", ("--loopback", "--follow-default"))):
            with self.subTest(device):
                self.path = self.path.with_name(device)
                sound = np.sin(np.arange(RATE) * 0.05).astype(np.float32) * 0.5
                self.devices.sound(device, sound)
                before = time.time()
                with self.capture("имя", "mic", "--device", device, "--rate", str(RATE), *more) as started:
                    got, reader = self.read(RATE)
                    self.assertIsNone(started.poll())
                    self.assertEqual(reader.info()["name"], "имя")
                    self.assertTrue(processtable.pid_alive(reader.info()["pid"]))
                    begin = journalwriter.time_of(self.path, 0)
                np.testing.assert_allclose(got, sound, atol=2 / 32768)
                self.assertTrue(before - 0.1 < begin < before + 5, begin - before)
                self.assertEqual(started.returncode, 0)
                self.assertTrue(reader.ended())
                self.assertIsNone(reader.error())

    def test_failed_device(self):
        with self.device("weak") as started:
            started.wait(10)
            error = journalreader.Reader(self.path).error()
        self.assertIn("захват звука weak прервался: устройство отказало: Слабая", error)

    def remote(self, name, how):
        """Захват с другой машины: вместо ssh - FAKE_SSH."""
        return self.capture(name, "remote", "--rate", str(RATE), "--source-rate", "16000", "--host", "u@h", "--",
                            sys.executable, "-c", FAKE_SSH, how)

    def test_remote_sound_by_its_clock(self):
        """--ssh: зависание сети не сдвигает время звука, частота - журнала."""
        before = time.time()
        with self.remote("u@h", "ok") as started:
            got, reader = self.read(2 * RATE - 10)
            self.assertEqual(reader.info()["name"], "u@h")
            times = [journalwriter.time_of(self.path, int(s * RATE)) for s in (0.2, 0.9, 1.5, 1.9)]
        self.assertEqual(started.returncode, 0)
        self.assertTrue(before < times[0] < before + 5)
        steps = np.diff(times)
        np.testing.assert_allclose(steps, [0.7, 0.6, 0.4], atol=0.03)
        for block in (0, 30, 70, 99):  # звук блока - на своём месте
            self.assertAlmostEqual(got[block * 960 + 480] * 32768, 1000 + block, delta=1.5)

    def test_remote_broken(self):
        with self.remote("u@h: выход", "break") as started:
            started.wait(20)
            error = journalreader.Reader(self.path).error()
        self.assertEqual(error, "захват звука по ssh с u@h прервался: Connection reset by peer")


if __name__ == "__main__":
    unittest.main()
