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
from bormotograf.system import audio, native
from bormotograf.voice import playback
from tests.answering import PLAY_BUFFER_S, play


class ParseTest(unittest.TestCase):
    def test_parse_helper_json(self):
        parsed = audio.parse_devices(b'{"outputs": [{"id": "77", "name": "Speakers"}], "inputs": '
                                     b'[{"id": "77", "name": "Speakers", "loopback": true}, '
                                     b'{"id": "90", "name": "Mic", "loopback": false}], '
                                     b'"default_output": "77", "default_input": null}')
        self.assertEqual(parsed.outputs, (audio.Device("77", "Speakers"),))
        self.assertEqual(parsed.microphones, (audio.Device("90", "Mic"),))
        self.assertIsNone(parsed.default_input)


@unittest.skipUnless(fakedevices.supported([native.path()] if native.path() else []),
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
        for patcher in (mock.patch.dict(os.environ, {**self.fake.env, "XDG_CONFIG_HOME": self.fake.path.as_posix()}),
                        # macOS: без Бормотограф.app - общее приложение не пересобирать из этой сборки помощника
                        mock.patch.object(native, "app", return_value=None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("BORMO_MIC", "BORMO_SPEAKER"):
            os.environ.pop(name, None)

    def test_devices_from_helper(self):
        listed = audio.devices()
        self.assertEqual([d.name for d in listed.outputs], ["Гарнитура", "HDMI"])
        self.assertEqual([d.name for d in listed.microphones], ["Гарнитура", "Веб-камера"])
        self.assertEqual(audio.microphone("камера").id, "webcam")

    def test_loopback_follows_only_default_output(self):
        """Linux: запись звука выхода идёт за выходом по умолчанию, пока его не выбрали явно (#247)."""
        follows = sys.platform.startswith("linux")
        found = audio.loopback()
        self.assertEqual((found.id, found.isloopback, found.follow_default), ("headset.monitor", True, follows))
        self.assertFalse(audio.loopback("гарнитура").follow_default)
        with mock.patch.dict(os.environ, {"BORMO_SPEAKER": "headset"}):
            self.assertFalse(audio.loopback().follow_default)
        config = self.fake.path / "bormotograf" / "config.json"
        config.parent.mkdir()
        config.write_text('{"devices": {"speaker": "headset"}}', encoding="utf-8")
        self.assertFalse(audio.loopback().follow_default)

    def test_output_without_loopback(self):
        with self.assertRaises(SystemExit) as error:
            audio.loopback("hdmi")
        self.assertIn("BlackHole", str(error.exception))

    def test_unknown_device_lists_inputs(self):
        with self.assertRaises(SystemExit) as error:
            audio.microphone("нет-такого")
        self.assertIn("нет-такого", str(error.exception))
        self.assertIn("Веб-камера (webcam)", str(error.exception))

    def test_without_microphone(self):
        self.fake.inputs.clear()
        self.fake.default_input = None
        self.fake.write()
        with self.assertRaises(SystemExit) as error:
            audio.microphone()
        self.assertIn("нет микрофона", str(error.exception))

    def test_frames_from_input(self):
        tone = np.sin(np.arange(4800) * 2 * np.pi * 440 / 48000).astype(np.float32) * 0.5
        self.fake.sound("mic", tone)
        with audio.microphone().recorder(samplerate=16000) as recorder:
            joined = np.concatenate([recorder.record(480)[:, 0] for _ in range(10)])
        self.assertEqual(len(joined), 4800)
        self.assertGreater(np.abs(joined[:1500]).max(), 0.4)  # 0.1 с тона
        self.assertEqual(np.abs(joined[1700:]).max(), 0.0)  # потом тишина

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
        stop = threading.Event()
        threading.Timer(0.5, stop.set).start()
        t0 = time.monotonic()
        self.assertTrue(play(np.zeros(16000 * 5, np.float32), 16000, stop=stop))
        self.assertLess(time.monotonic() - t0, 0.5 + PLAY_BUFFER_S + 0.3)
        played = len(self.fake.played("headset")) / 16000
        self.assertGreater(played, 0.3)
        self.assertLess(played, 0.5 + PLAY_BUFFER_S)

    def test_unknown_output_reported(self):
        with self.assertRaises(SystemExit) as error:
            play(np.zeros(160, np.float32), 16000, "--speaker", "нет-такого")
        self.assertIn("'нет-такого' среди выходов", str(error.exception))

    def test_marked_answer(self):
        """Пока ответ звучит, лежит отметка "сейчас играет"; потом он - в журнале, по которому запись
        звонка узнаёт подсказки."""
        with mock.patch.dict(os.environ, {"BORMO_MODELS": str(self.fake.path)}):
            folder, during = playback.played_path().parent, []
            began = time.time()
            self.assertFalse(play(np.zeros(16000, np.float32), 16000, "--marked",
                                  on_start=lambda t: during.append(len(list(folder.glob("now.*"))))))
            self.assertEqual((during, list(folder.glob("now.*"))), ([1], []))
            self.assertEqual(len(playback.played_between(began, time.time())), 1)
            play(np.zeros(160, np.float32), 16000)  # без отметки: проверка звука
            self.assertEqual(len(playback.played_between(began, time.time())), 1)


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

    def test_sound_server_unreachable_explained(self):
        """Причина сбоя помощника - его словами, без приставки "помощник: "."""
        stderr = ("помощник: нет связи со звуковым сервером (PulseAudio или PipeWire): он не запущен "
                  "или процессу не виден его сокет (XDG_RUNTIME_DIR, PULSE_SERVER): /x/pulse/native\n").encode()
        failed = mock.Mock(returncode=1, stdout=b"", stderr=stderr)
        with mock.patch.object(audio.subprocess, "run", return_value=failed), \
                mock.patch.object(helper, "path", return_value=Path("/x/bormotograf")), \
                self.assertRaises(SystemExit) as caught:
            audio.devices()
        self.assertTrue(str(caught.exception).startswith("нет связи со звуковым сервером"), caught.exception)


if __name__ == "__main__":
    unittest.main()
