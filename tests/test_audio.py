"""Выбор устройств звука: id в PulseAudio и WASAPI - строки, в CoreAudio (macOS) - числа."""

import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import fakedevices
import numpy as np

from bormotograf.core import helper
from tests.answering import PLAY_BUFFER_S, play

ANSWER_S = 60
STOP_WAITS = 4  # коротких ожиданий подряд от команды "стоп" до тишины: в answering.py, answer и play


def wait_lateness():
    """На сколько секунд опаздывает короткое ожидание: в macOS на GitHub - на 0,1, обычно - на доли мс (#295)."""
    step_s, late = 0.02, []
    for _ in range(5):
        began = time.monotonic()
        time.sleep(step_s)
        late.append(time.monotonic() - began - step_s)
    return max(late)


@unittest.skipUnless(fakedevices.supported([helper.path()] if helper.path() else []),
                     "помощник этой сборки не умеет подменённые устройства")
class HelperDevicesTest(unittest.TestCase):
    """Перечень, запись и воспроизведение - настоящим помощником на подменённых устройствах (#232)."""

    def setUp(self):
        self.fake = fakedevices.FakeDevices(
            [("headset", "Гарнитура"), ("hdmi", "HDMI")],
            [("headset.monitor", "Monitor of Гарнитура", {"loopback": True}), ("mic", "Гарнитура"),
             ("webcam", "Веб-камера")])
        self.fake.write()
        self.addCleanup(self.fake.cleanup)
        patcher = mock.patch.dict(os.environ, {**self.fake.env, "XDG_CONFIG_HOME": self.fake.path.as_posix()})
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("BORMO_MIC", "BORMO_SPEAKER"):
            os.environ.pop(name, None)

    def device(self, *asked):
        """Ответ команды device; отказ - SystemExit."""
        return helper.ask("device", *asked, timeout=ANSWER_S)

    def test_loopback_follows_only_default_output(self):
        """Linux: запись звука выхода идёт за выходом по умолчанию, пока его не выбрали явно (#247)."""
        follows = sys.platform.startswith("linux")
        found = self.device("loopback")
        self.assertEqual((found["id"], found["loopback"], found["follow_default"]), ("headset.monitor", True, follows))
        self.assertFalse(self.device("loopback", "гарнитура")["follow_default"])
        with mock.patch.dict(os.environ, {"BORMO_SPEAKER": "headset"}):
            self.assertFalse(self.device("loopback")["follow_default"])
        config = self.fake.path / "bormotograf" / "config.json"
        config.parent.mkdir()
        config.write_text('{"devices": {"speaker": "headset"}}', encoding="utf-8")
        self.assertFalse(self.device("loopback")["follow_default"])

    def test_output_without_loopback(self):
        with self.assertRaises(SystemExit) as error:
            self.device("loopback", "hdmi")
        self.assertIn("BlackHole", str(error.exception))

    def test_unknown_device_lists_inputs(self):
        self.assertEqual(self.device("mic", "камера")["id"], "webcam")
        with self.assertRaises(SystemExit) as error:
            self.device("mic", "нет-такого")
        self.assertIn("нет-такого", str(error.exception))
        self.assertIn("Веб-камера (webcam)", str(error.exception))

    def test_without_microphone(self):
        self.fake.inputs.clear()
        self.fake.default_input = None
        self.fake.write()
        with self.assertRaises(SystemExit) as error:
            self.device("mic")
        self.assertIn("нет микрофона", str(error.exception))

    def test_play_whole_on_chosen_output(self):
        audio_ = np.full(16000, 0.25, np.float32)
        t0 = time.monotonic()
        starts = []
        self.assertFalse(play(audio_, 16000, "--speaker", "hdmi", stop=threading.Event(), on_start=starts.append))
        took = time.monotonic() - t0
        self.assertGreaterEqual(took, 0.95)
        self.assertLess(took, 1.5)
        self.assertEqual(len(starts), 1)
        played = self.fake.played("hdmi")
        self.assertEqual(len(played), 16000)
        self.assertAlmostEqual(float(played.mean()), 0.25, places=3)
        self.assertEqual(len(self.fake.played("headset")), 0)

    def test_play_interrupted(self):
        stop, stops = threading.Event(), []
        late_s = STOP_WAITS * wait_lateness()
        t0 = time.monotonic()
        threading.Timer(0.5, lambda: (stops.append(time.monotonic() - t0), stop.set())).start()
        self.assertTrue(play(np.zeros(16000 * 5, np.float32), 16000, stop=stop))
        self.assertLess(time.monotonic() - t0, stops[0] + PLAY_BUFFER_S + late_s + 0.3)
        played = len(self.fake.played("headset")) / 16000
        self.assertGreater(played, 0.3)
        self.assertLess(played, stops[0] + PLAY_BUFFER_S + late_s)

    def test_unknown_output_reported(self):
        with self.assertRaises(SystemExit) as error:
            play(np.zeros(160, np.float32), 16000, "--speaker", "нет-такого")
        self.assertIn("'нет-такого' среди выходов", str(error.exception))

    def test_marked_answer(self):
        """Пока ответ звучит, лежит отметка "сейчас играет"; потом он - в журнале, по которому запись
        звонка узнаёт подсказки."""
        with mock.patch.dict(os.environ, {"BORMO_MODELS": str(self.fake.path)}):
            folder, during = self.fake.path / "playing", []
            self.assertFalse(play(np.zeros(16000, np.float32), 16000, "--marked",
                                  on_start=lambda t: during.append(len(list(folder.glob("now.*"))))))
            self.assertEqual((during, list(folder.glob("now.*"))), ([1], []))
            self.assertEqual(len((folder / "log").read_text().splitlines()), 1)
            play(np.zeros(160, np.float32), 16000)  # без отметки: проверка звука
            self.assertEqual(len((folder / "log").read_text().splitlines()), 1)


# Подменный ssh: ведёт себя как `bormotograf play` на той машине (native/play.rs) - кадры
# из stdin, отметки start и end, обрыв без end - "stopped"; играет в 20 раз быстрее.
FAKE_PLAYER = r"""
import sys, time
log = open(sys.argv[1], "a")
mode = sys.argv[2]
if mode == "fail":
    sys.stderr.write("ssh: connect to host laptop: No route to host\n"); sys.exit(255)
rate = int(sys.argv[-1].rsplit(" ", 1)[-1])
started, began, played = False, 0.0, 0.0
while True:
    line = sys.stdin.buffer.readline()
    if not line:
        log.write("stopped\n"); sys.exit(0)
    if line == b"end\n":
        break
    size = int(line.split()[1])
    data = sys.stdin.buffer.read(size)
    if len(data) < size:
        log.write("stopped\n"); sys.exit(0)
    log.write(f"chunk {size}\n"); log.flush()
    if not started:
        started = True; print("start", flush=True); began = time.monotonic()
    played += size / 2 / rate / 20
# куски пришли быстрее звука: доигрывает, а закрытый до конца stdin - по-прежнему "замолчать"
import select
while time.monotonic() < began + played:
    if select.select([sys.stdin], [], [], 0.02)[0] and not sys.stdin.buffer.read(1):
        log.write("stopped\n"); sys.exit(0)
print("end", flush=True)
log.write("end\n")
"""


@unittest.skipUnless(sys.platform.startswith("linux"), "подменный ssh - скрипт sh")
class SshPlayTest(unittest.TestCase):
    """Ответ агента по --ssh: кусками через помощника на той машине, обрыв и ошибки ssh (#224)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = Path(self.tmp.name) / "log"
        patcher = mock.patch.dict(os.environ, {"PATH": f"{self.tmp.name}{os.pathsep}{os.environ['PATH']}"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_ssh(self, mode="play", delay_s=0.0):
        script = Path(self.tmp.name) / "player.py"
        script.write_text(FAKE_PLAYER)
        ssh = Path(self.tmp.name) / "ssh"
        ssh.write_text(f'#!/bin/sh\nsleep {delay_s}\nexec "{sys.executable}" "{script}" "{self.log}" {mode} "$@"\n')
        ssh.chmod(ssh.stat().st_mode | stat.S_IEXEC)

    def events(self):
        return self.log.read_text().split() if self.log.exists() else []

    def test_whole_answer_played_in_pieces(self):
        self.fake_ssh()
        starts = []
        speech = np.sin(np.arange(16000 * 10) / 5).astype(np.float32) * 0.3
        self.assertFalse(play(speech, 16000, "--ssh", "laptop", "--helper", "/fake/bormotograf", on_start=starts.append))
        log = self.events()
        self.assertEqual(log[-1], "end")
        sizes = [int(n) for n in log[1:-1:2]]
        self.assertGreater(len(sizes), 2)  # кусками, а не одним
        self.assertEqual(sum(sizes), 16000 * 10 * 2)
        self.assertEqual(len(starts), 1)

    def test_interrupted_answer_stops_there(self):
        """Перебили: помощник видит закрытый stdin без end и смолкает, play возвращает True быстро."""
        self.fake_ssh()
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        began = time.monotonic()
        speech = np.zeros(16000 * 200, dtype=np.float32)  # 200 с, в подмене - 10 с
        self.assertTrue(play(speech, 16000, "--ssh", "laptop", "--helper", "/fake/bormotograf", stop=stop))
        self.assertLess(time.monotonic() - began, 3)
        self.assertEqual(self.events()[-1], "stopped")

    def test_interrupted_after_all_pieces_sent(self):
        """Сеть быстрее звука: все куски и end ушли сразу, а перебили позже - звук всё равно обрывается."""
        self.fake_ssh()
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        speech = np.zeros(16000 * 40, dtype=np.float32)  # 40 с, в подмене - 2 с, пересылка - мгновенно
        self.assertTrue(play(speech, 16000, "--ssh", "laptop", "--helper", "/fake/bormotograf", stop=stop))
        self.assertEqual(self.events()[-1], "stopped")

    def test_start_mark_from_remote(self):
        """Начало звука - по отметке помощника, а не по запуску ssh."""
        self.fake_ssh(delay_s=0.4)
        starts = []
        before = time.time()
        play(np.zeros(1600, dtype=np.float32), 16000, "--ssh", "laptop", "--helper", "/fake/bormotograf", on_start=starts.append)
        self.assertEqual(len(starts), 1)
        self.assertGreaterEqual(starts[0] - before, 0.35)

    def test_ssh_failure_reported(self):
        self.fake_ssh("fail")
        with self.assertRaises(SystemExit) as e:
            play(np.zeros(1600, dtype=np.float32), 16000, "--ssh", "laptop", "--helper", "/fake/bormotograf", stop=threading.Event())
        self.assertIn("laptop", str(e.exception.code))
        self.assertIn("No route to host", str(e.exception.code))


class RuntimeDirTest(unittest.TestCase):
    """Окружение без XDG_RUNTIME_DIR (расширение Claude Desktop, #103)."""

    def test_default_runtime_dir(self):
        import bormotograf

        with mock.patch.dict(os.environ, {}, clear=False), mock.patch("sys.platform", "linux"), \
                mock.patch("os.path.isdir", return_value=True), mock.patch("os.access", return_value=True), \
                mock.patch("os.getuid", return_value=1234, create=True):
            os.environ.pop("XDG_RUNTIME_DIR", None)
            bormotograf._runtime_dir()
            self.assertEqual(os.environ["XDG_RUNTIME_DIR"], "/run/user/1234")
            os.environ["XDG_RUNTIME_DIR"] = "/свой"
            bormotograf._runtime_dir()
            self.assertEqual(os.environ["XDG_RUNTIME_DIR"], "/свой")  # заданную не трогаем
        with mock.patch.dict(os.environ, {}, clear=False), mock.patch("sys.platform", "darwin"):
            os.environ.pop("XDG_RUNTIME_DIR", None)
            bormotograf._runtime_dir()
            self.assertNotIn("XDG_RUNTIME_DIR", os.environ)  # не Linux - не нужна


if __name__ == "__main__":
    unittest.main()
