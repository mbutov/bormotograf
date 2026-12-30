"""Громкость входа в системе (--mic-gain system, #99): подменный pactl, возврат прежней громкости."""

import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from bormotograf.core import models
from bormotograf.system import mute
from bormotograf.voice import micvolume, stt

PACTL = """#!/bin/sh
# подменный pactl: громкость входа в файле, ответ - как у настоящего
state="$(dirname "$0")/volume"
case "$1" in
  get-source-volume) v=$(cat "$state" 2>/dev/null || echo 26214)
    echo "Volume: front-left: $v /  40% / -23.88 dB,   front-right: $v /  40% / -23.88 dB" ;;
  set-source-volume) echo "$3" > "$state"; echo "$3" >> "$(dirname "$0")/history" ;;
esac
"""


class StepTest(unittest.TestCase):
    def test_steps(self):
        target = stt.GAIN_TARGET_DB
        self.assertIsNone(micvolume.step(0.5, target, 0.3))  # речь на рабочем уровне - не трогать
        self.assertEqual(micvolume.step(0.5, target - 30, 0.01), 0.7)  # тихо: шаг не больше STEP_UP
        self.assertEqual(micvolume.step(0.5, target - 7, 0.05), round(0.5 * 10 ** (7 / 60), 2))  # по разнице
        self.assertEqual(micvolume.step(0.9, target - 30, 0.01), 1.0)  # выше 100% - нет
        self.assertIsNone(micvolume.step(1.0, target - 30, 0.01))
        self.assertEqual(micvolume.step(0.5, target + 10, 0.5), 0.4)  # громко - убавить
        self.assertEqual(micvolume.step(0.5, target, 0.99), 0.4)  # перегруз - убавить


@unittest.skipUnless(sys.platform.startswith("linux"), "подменный pactl - скрипт sh")
class SystemVolumeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        bin_dir = Path(self.tmp.name)
        pactl = bin_dir / "pactl"
        pactl.write_text(PACTL, encoding="utf-8")
        pactl.chmod(pactl.stat().st_mode | stat.S_IEXEC)
        self.volume_file, self.history = bin_dir / "volume", bin_dir / "history"
        for patcher in (mock.patch.dict(os.environ, {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                                                     "BORMO_MODELS": str(bin_dir / "home")}),
                        mock.patch.object(mute, "target", return_value=([], "headset")),
                        mock.patch.object(mute, "supported", return_value=True),
                        mock.patch.object(micvolume, "PERIOD_S", 0.0)):
            patcher.start()
            self.addCleanup(patcher.stop)
        models.home().mkdir(parents=True, exist_ok=True)

    def wait_volume(self, expected):
        deadline = time.time() + 5
        while time.time() < deadline:
            if self.volume_file.exists() and self.volume_file.read_text().strip() == expected:
                return
            time.sleep(0.02)
        self.fail(f"громкость {self.volume_file.read_text().strip() if self.volume_file.exists() else '?'}, "
                  f"ждали {expected}")

    def test_raised_then_restored(self):
        volume = micvolume.SystemVolume()
        self.assertEqual(volume.original, 26214 / micvolume.PA_NORM)
        marks = json.loads((models.home() / "muted.json").read_text(encoding="utf-8"))
        self.assertIn("volume:local:headset", marks)  # сторож вернёт громкость, если рабочий упадёт
        self.assertFalse(mute.active())  # это не выключенный микрофон: предупреждение о тишине не глушится
        volume.observe(stt.GAIN_TARGET_DB - 30, 0.01)
        self.wait_volume("36700")
        volume.close()
        self.assertEqual(self.volume_file.read_text().strip(), "26214")
        self.assertFalse((models.home() / "muted.json").exists())

    def test_restore_failure_left_to_supervisor(self):
        volume = micvolume.SystemVolume()
        volume.observe(stt.GAIN_TARGET_DB - 30, 0.01)
        self.wait_volume("36700")
        with mock.patch.object(micvolume, "_set", side_effect=OSError("ssh: нет связи")), \
                mock.patch.object(micvolume, "RESTORE_PAUSE_S", 0):
            volume.close()
        self.assertEqual(self.volume_file.read_text().strip(), "36700")
        marks = json.loads((models.home() / "muted.json").read_text(encoding="utf-8"))
        subprocess.run(marks["volume:local:headset"], check=True)  # её выполнит сторож
        self.assertEqual(self.volume_file.read_text().strip(), "26214")

    def test_period_and_unchanged_volume_not_set(self):
        with mock.patch.object(micvolume, "PERIOD_S", 60.0):
            volume = micvolume.SystemVolume()
            volume.observe(stt.GAIN_TARGET_DB - 30, 0.01)
            self.wait_volume("36700")
            volume.observe(stt.GAIN_TARGET_DB - 30, 0.01)  # раньше PERIOD_S - не трогать
            time.sleep(0.3)
            volume.close()
        self.assertEqual(self.history.read_text().split(), ["36700", "26214"])

    def test_unknown_volume_not_touched(self):
        notes = []
        with mock.patch.object(micvolume, "_get", side_effect=OSError("нет pactl")):
            volume = micvolume.SystemVolume(note=notes.append)
        volume.observe(stt.GAIN_TARGET_DB - 30, 0.01)
        volume.close()
        self.assertIn("не трогаю", notes[0])
        self.assertFalse(self.history.exists())


class HungVolumeApiTest(unittest.TestCase):
    """API громкости завис посреди подстройки: close() не ждёт его, а громкость всё равно возвращается."""

    def test_late_set_restored_by_thread(self):
        entered, release = threading.Event(), threading.Event()
        calls = []

        def set_volume(prefix, source, value):
            calls.append(value)
            if len(calls) == 1:  # подстройка зависла
                entered.set()
                release.wait(10)

        forget = mock.Mock()
        for patcher in (mock.patch.object(mute, "supported", return_value=True),
                        mock.patch.object(mute, "target", return_value=([], "headset")),
                        mock.patch.object(mute, "remember"), mock.patch.object(mute, "forget", forget),
                        mock.patch.object(micvolume, "_get", return_value=0.4),
                        mock.patch.object(micvolume, "_set", set_volume),
                        mock.patch.object(micvolume, "_restore_command", return_value=["pactl"]),
                        mock.patch.object(micvolume, "PERIOD_S", 0.0),
                        mock.patch.object(micvolume, "JOIN_S", 0.0),
                        mock.patch("sys.stderr", io.StringIO())):
            patcher.start()
            self.addCleanup(patcher.stop)
        volume = micvolume.SystemVolume()
        thread = volume.thread
        volume.observe(stt.GAIN_TARGET_DB - 30, 0.01)
        self.assertTrue(entered.wait(5))
        volume.close()  # поток ещё в _set: вернуть сейчас - и поздний _set перебил бы прежнюю громкость
        self.assertEqual(calls, [0.56])
        forget.assert_not_called()  # отметка для сторожа остаётся, пока громкость не вернулась
        release.set()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(calls, [0.56, 0.4])  # после позднего _set прежняя громкость - последней
        forget.assert_called_once()


class FollowTest(unittest.TestCase):
    def test_phrase_level_and_peak(self):
        seen = []
        volume = mock.Mock(observe=lambda level, peak: seen.append((level, peak)))
        seg = mock.Mock(spoken=[(1.0, -55.0)])
        micvolume.follow(volume, seg, np.array([0.1, -0.3, 0.2], np.float32))
        self.assertEqual(seen, [(-55.0, np.float32(0.3))])
        micvolume.follow(None, seg, np.zeros(3, np.float32))  # без --mic-gain system - ничего


if __name__ == "__main__":
    unittest.main()
