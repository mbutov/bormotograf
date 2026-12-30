"""bormo record целиком: настоящая запись с подменных устройств; экран - через подменный ffmpeg (#236)."""

import json
import os
import signal
import sys
import unittest

import numpy as np

from tests import audiofiles, daemon
from tests.bormo import Bormo
from tests.daemon import R, until

SOUND = {"mic": "auto", "speaker": "auto", "mix": True, "video": "none"}
SCREEN = {**SOUND, "video": "desktop", "fps": 10}
START_S = 30
TITLES = ["микрофон", "собеседники", "вместе"]
MONITORS = "Monitors: 1\n 0: +*HDMI-1 1367/300x768/200+0+0  HDMI-1\n"

# читает звук, пока bormo его отдаёт; в файл записи - свои аргументы и сколько пришло
FFMPEG = """import json, pathlib, signal, socket, sys, threading
if "-h" in sys.argv:
    sys.exit(print("-thread_queue_size  set the maximum number of queued packets from the demuxer"))
stopped = threading.Event()
signal.signal(signal.SIGINT, lambda *_: stopped.set())
got = {}
def read(url):
    with socket.socket(socket.AF_UNIX) as sound:
        sound.connect(url.removeprefix("unix://"))
        got[url] = 0
        while data := sound.recv(1 << 16):
            got[url] += len(data)
readers = [threading.Thread(target=read, args=(url,)) for url in sys.argv if url.startswith("unix://")]
for reader in readers:
    reader.start()
with open(sys.argv[-1], "x") as target:
    while not stopped.wait(0.05):
        pass
    for reader in readers:
        reader.join()
    json.dump({"args": sys.argv[1:-1], "bytes": list(got.values())}, target)
sys.exit(255)
"""


def tone(hz, seconds=60):
    return (0.3 * np.sin(2 * np.pi * hz * np.arange(int(R * seconds)) / R)).astype(np.float32)


def strength(sound, hz):
    """Доля тона hz: у чистого тона 0.3 - около 0.3."""
    return 2 * abs(np.dot(sound, np.exp(-2j * np.pi * hz * np.arange(len(sound)) / R))) / len(sound)


class RecordCase(unittest.TestCase):
    def setUp(self):
        self.bormo = Bormo(self, mic=tone(500), out=tone(1500), BORMO_NO_SERVER="1")
        self.config = self.bormo.home / "bormotograf"
        self.config.mkdir()
        self.mark = self.config / "record.pid"
        self.settings(SOUND)

    def settings(self, settings):
        (self.config / "record.json").write_text(json.dumps(settings), encoding="utf-8")

    def record(self, name="звонок.mka"):
        """Идущая запись и её файл."""
        target = self.bormo.tmp / name
        process = self.bormo.start("record", "-o", str(target))

        def started():
            self.assertIsNone(process.poll(), process.stderr.read() if process.poll() is not None else "")
            return self.mark.exists() and target.exists()

        until(started, START_S)
        return process, target

    def finished(self, process, code=0):
        """stderr записи, которая закончилась с кодом code."""
        said = process.communicate(timeout=START_S)[1]
        self.assertEqual(process.returncode, code, said)
        self.assertFalse(self.mark.exists())
        return said


@unittest.skipUnless(daemon.available(), "нет помощника с подменёнными устройствами")
class SoundTest(RecordCase):
    def test_tracks_until_stop(self):
        process, target = self.record()
        until(lambda: target.stat().st_size > 20000, START_S)
        busy = self.bormo("record", "-o", str(self.bormo.tmp / "вторая.mka"))
        self.assertEqual(busy.returncode, 1)
        self.assertIn("запись уже идёт", busy.stderr)
        stopped = self.bormo("record", "--stop")
        self.assertEqual((stopped.returncode, stopped.stderr.strip()), (0, f"запись остановлена: {target}"))
        self.assertIn("записано: ", self.finished(process))
        tracks = [audiofiles.decode(target, index) for index in range(3)]
        self.assertEqual([track["title"] for track in audiofiles.tracks(target)], TITLES)
        heard = [[strength(track[-R:], hz) > 0.1 for hz in (500, 1500)] for track in tracks]
        self.assertEqual(heard, [[True, False], [False, True], [True, True]])
        self.assertLess(max(map(len, tracks)) - min(map(len, tracks)), R // 10)

    def test_prompts_of_agent_marked(self):
        """Голос агента слышен в дорожке собеседников: record отмечает его для transcribe (#144)."""
        process, target = self.record()
        self.bormo.ok("say", "подсказка")
        self.bormo.ok("record", "--stop")
        self.finished(process)
        (marks,) = (self.bormo.home / "said").glob("*.json")
        ((begin, end),) = json.loads(marks.read_text(encoding="utf-8"))["said"]
        self.assertTrue(0 <= begin < end < len(audiofiles.decode(target, 0)) / R + 1, (begin, end))

    @unittest.skipIf(sys.platform == "win32", "TERM - сигнал Unix")
    def test_signal_closes_file(self):
        process, target = self.record()
        process.send_signal(signal.SIGTERM)
        self.finished(process)
        self.assertEqual(len(audiofiles.tracks(target)), 3)

    def test_nothing_to_stop(self):
        """Записи нет, она умерла или её номер достался другой программе."""
        gone = self.bormo.start("--version")
        gone.wait()
        for pid in (None, gone.pid, os.getpid()):
            if pid:
                self.mark.write_text(json.dumps({"pid": pid, "target": "x.mkv"}), encoding="utf-8")
            done = self.bormo("record", "--stop")
            self.assertEqual((done.returncode, done.stderr.strip()), (1, "запись не идёт"), pid)
            self.assertFalse(self.mark.exists())
            self.assertFalse((self.config / "record.stop").exists())

    def test_refused(self):
        target = self.bormo.tmp / "есть.mka"
        target.write_text("важное", encoding="utf-8")
        done = self.bormo("record", "-o", str(target))
        self.assertEqual(done.returncode, 1)
        self.assertIn("уже есть", done.stderr)
        self.assertEqual(target.read_text(encoding="utf-8"), "важное")
        (self.config / "record.json").unlink()
        done = self.bormo("record")
        self.assertEqual(done.returncode, 1)
        self.assertIn("настройки записи не сохранены", done.stderr)


@unittest.skipUnless(sys.platform == "linux" and daemon.available(), "экраны X11")
class ScreenTest(RecordCase):
    def setUp(self):
        super().setUp()
        self.settings(SCREEN)
        self.bin = self.bormo.tmp / "bin"
        self.bin.mkdir()
        self.program("xrandr", f"print({MONITORS!r})")
        self.program("ffmpeg", FFMPEG)
        self.bormo.env.update(PATH=f"{self.bin}:/usr/bin:/bin", DISPLAY=":77", XDG_SESSION_TYPE="x11")
        self.bormo.env.pop("WAYLAND_DISPLAY", None)

    def program(self, name, text):
        path = self.bin / name
        path.write_text(f"#!{sys.executable}\n{text}", encoding="utf-8")
        path.chmod(0o755)

    def test_ffmpeg_gets_screen_and_sound(self):
        process, target = self.record("звонок.mkv")
        self.bormo.ok("record", "--stop")
        self.finished(process)
        done = json.loads(target.read_text(encoding="utf-8"))
        line = " ".join(done["args"])
        self.assertIn("-thread_queue_size 1024 -f x11grab -framerate 10 -video_size 1366x768 -i :77+0,0", line)
        self.assertEqual([f"title={title}" in line for title in TITLES], [True] * 3)
        self.assertEqual(len(done["bytes"]), 2)
        self.assertGreater(min(done["bytes"]), 0)

    def test_failed_ffmpeg(self):
        """ffmpeg не начал: код ошибки, ни файла, ни отметки о записи."""
        self.program("ffmpeg", "import sys\nsys.exit(0 if '-h' in sys.argv else 3)")
        target = self.bormo.tmp / "звонок.mkv"
        self.assertEqual(self.bormo("record", "-o", str(target)).returncode, 3)
        self.assertFalse(target.exists() or self.mark.exists())

    def test_refused_before_recording(self):
        self.bormo.env.update(XDG_SESSION_TYPE="wayland")
        self.assertIn("сеанс Wayland", self.bormo("record").stderr)
        self.bormo.env.update(XDG_SESSION_TYPE="x11", PATH=str(self.bin))
        (self.bin / "ffmpeg").unlink()
        done = self.bormo("record")
        self.assertEqual(done.returncode, 1)
        self.assertIn("нужен ffmpeg", done.stderr)


if __name__ == "__main__":
    unittest.main()
