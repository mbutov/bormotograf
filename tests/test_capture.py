"""Захват звука помощником (`bormotograf capture`, #235): журнал, который он пишет, читает bormo.

Устройства подменены (fakedevices.py), ssh - программой, которая отдаёт блоки `listen`.
"""

import contextlib
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from bormotograf.core import helper, models
from bormotograf.service import hub
from bormotograf.system import journal, native, remote
from tests import fakedevices

RATE = journal.CAPTURE_RATE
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


@unittest.skipUnless(native.path() and fakedevices.supported([native.path()]), "нет помощника bormotograf")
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
    def capture(self, kind, spec=None, host=None):
        started = hub.Capture(kind, spec, host, self.path)
        try:
            yield started
        finally:
            started.close()

    def read(self, count):
        """Первые count сэмплов журнала."""
        reader = journal.Reader(self.path)
        got = []
        self.assertTrue(wait_for(lambda: got.append(reader.read()) or sum(map(len, got)) >= count),
                        reader.error() or "звука в журнале нет")
        return np.concatenate(got)[:count], reader

    def test_microphone_and_output(self):
        """Звук входа и выхода - в журнале без изменений, имя и время - как у источника."""
        for kind, device, name in (("mic", "mic", "Гарнитура"), ("out", "headset.monitor", "Monitor of Гарнитура")):
            with self.subTest(kind):
                self.path = self.path.with_name(kind)
                sound = np.sin(np.arange(RATE) * 0.05).astype(np.float32) * 0.5
                self.devices.sound(device, sound)
                before = time.time()
                with self.capture(kind) as started:
                    got, reader = self.read(RATE)
                    self.assertTrue(started.alive())
                    self.assertEqual(reader.info()["name"], name)
                    self.assertTrue(models.pid_alive(reader.info()["pid"]))  # в macOS - за посредником host
                    begin = reader.time_of(0)
                np.testing.assert_allclose(got, sound, atol=2 / 32768)
                self.assertTrue(before - 0.1 < begin < before + 5, begin - before)
                self.assertEqual(started.proc.returncode, 0)
                self.assertTrue(reader.ended())
                self.assertIsNone(reader.error())

    def test_failed_device(self):
        with self.capture("mic", "слабая") as started:
            started.proc.wait(10)
            error = journal.Reader(self.path).error()
        self.assertIn("захват звука Слабая прервался: устройство отказало: Слабая", error)

    def test_unknown_device(self):
        """Нет такого микрофона - ошибка сразу, без процесса захвата."""
        with self.assertRaises(SystemExit) as failed:
            hub.Capture("mic", "нет-такого", None, self.path)
        self.assertIn("нет устройства 'нет-такого' среди входов", str(failed.exception))
        self.assertFalse(self.path.exists())

    def remote(self, how):
        command = [sys.executable, "-c", FAKE_SSH, how]
        return mock.patch.object(remote, "listen_command", lambda host, output=False: command)

    def test_remote_sound_by_its_clock(self):
        """--ssh: зависание сети не сдвигает время звука, частота - журнала."""
        before = time.time()
        with self.remote("ok"), self.capture("mic", host="u@h") as started:
            got, reader = self.read(2 * RATE - 10)
            self.assertEqual(reader.info()["name"], "u@h")
            times = [reader.time_of(int(s * RATE)) for s in (0.2, 0.9, 1.5, 1.9)]
        self.assertEqual(started.proc.returncode, 0)
        self.assertTrue(before < times[0] < before + 5)
        steps = np.diff(times)
        np.testing.assert_allclose(steps, [0.7, 0.6, 0.4], atol=0.03)
        for block in (0, 30, 70, 99):  # звук блока - на своём месте
            self.assertAlmostEqual(got[block * 960 + 480] * 32768, 1000 + block, delta=1.5)

    def test_remote_broken(self):
        with self.remote("break"), self.capture("out", host="u@h") as started:
            started.proc.wait(20)
            error = journal.Reader(self.path).error()
        self.assertEqual(error, "захват звука по ssh с u@h прервался: Connection reset by peer")


class CommandTest(unittest.TestCase):
    """Команда захвата: что за устройство и от чьего имени."""

    HELPER = Path("/x/bormotograf")

    def command(self, *args, **kwargs):
        with mock.patch.object(helper, "path", return_value=self.HELPER), \
                mock.patch.object(native, "hosted", lambda cmd: ["host", *cmd]):
            return hub.capture_command(*args, **kwargs)

    def test_follows_default_output(self):
        from bormotograf.system import audio

        device = audio.Device("a.monitor", "Monitor of A", True, True)
        with mock.patch.object(audio, "loopback", return_value=device):
            self.assertEqual(self.command("out", None, None, "/j", ("raw",)),
                             ["host", str(self.HELPER), "capture", "--journal", "/j", "--name", "Monitor of A", "mic",
                              "--device", "a.monitor", "--rate", "48000", "--loopback", "--follow-default"])

    def test_process_tap(self):
        from bormotograf.system import audio

        with mock.patch.object(audio, "loopback", return_value=native.TapDevice()):
            self.assertEqual(self.command("out", None, None, "/j")[-3:], ["tap", "--rate", "48000"])

    def test_raw_microphone(self):
        from bormotograf.system import audio

        with mock.patch.object(audio, "microphone", return_value=audio.Device("m", "M")):
            self.assertIn("--raw", self.command("mic", None, None, "/j", ("raw", "typing")))
            self.assertNotIn("--raw", self.command("mic", None, None, "/j", ("typing",)))

    def test_remote_without_app(self):
        """Звук другой машины не требует разрешений этой: приложение macOS не нужно."""
        with mock.patch.object(remote, "helper", return_value="/h/bormotograf"):
            command = self.command("out", None, "u@h", "/j")
        self.assertEqual(command[0], str(self.HELPER))
        self.assertEqual(command[5:7], ["u@h: выход", "remote"])
        self.assertEqual(Path(command[command.index("--") + 1]).stem, "ssh")
        self.assertTrue(command[-1].endswith("listen --rate 16000 --output"))


if __name__ == "__main__":
    unittest.main()
