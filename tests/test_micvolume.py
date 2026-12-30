"""Громкость входа в системе (--mic-gain system, #99): подменённые устройства, возврат прежней громкости."""

import time
import unittest
from unittest import mock

import numpy as np

from bormotograf.core import helper
from bormotograf.voice import micvolume, playback, stt
from tests.test_mute import SUPPORTED, Microphone

QUIET = (stt.GAIN_TARGET_DB - 30, 0.01)


@unittest.skipUnless(SUPPORTED, "нет помощника с подменёнными устройствами")
class SystemVolumeTest(Microphone):
    def setUp(self):
        super().setUp()
        self.fake.control("mic", volume=0.4)

    def volume(self, **options):
        volume = micvolume.SystemVolume(note=self.notes.append, **options)
        self.addCleanup(volume.close)
        return volume

    def wait_done(self, *expected):
        deadline = time.time() + 10
        while time.time() < deadline and self.fake.controls("mic").get("done") != list(expected):
            time.sleep(0.02)
        self.assertEqual(self.done(), list(expected))

    def test_raised_then_restored(self):
        volume = self.volume()
        volume.observe(*QUIET)
        self.wait_done("volume", "volume 0.56")
        self.assertEqual(self.marks(), ["volume"])  # сторож вернёт громкость, если помощника снимут
        self.assertFalse(playback.mic_muted())  # это не выключенный микрофон: предупреждение о тишине не глушится
        volume.observe(*QUIET)  # раньше срока - не трогать
        volume.close()
        self.assertEqual(self.done(), ["volume", "volume 0.56", "volume 0.4"])
        self.assertEqual((self.marks(), self.notes), ([], []))

    def test_nothing_changed(self):
        volume = self.volume()
        volume.observe(stt.GAIN_TARGET_DB, 0.3)
        volume.observe(float("-inf"), 0.0)
        volume.close()
        self.assertEqual((self.done(), self.marks()), (["volume"], []))

    def test_killed_helper_left_to_supervisor(self):
        volume = self.volume()
        volume.observe(*QUIET)
        self.wait_done("volume", "volume 0.56")
        volume.process.kill()
        volume.process.wait(10)
        volume.observe(*QUIET)  # помощника нет - фразы идут дальше
        volume.close()
        self.assertEqual(self.fake.controls("mic")["volume"], 0.56)
        self.assertEqual(helper.ask("input", "restore", timeout=20), {"restored": 1})
        self.assertEqual(self.fake.controls("mic")["volume"], 0.4)

    def test_unknown_volume_not_touched(self):
        self.fake.control("mic", volume=0.4, fail=["volume"])
        volume = self.volume()
        volume.reader.join(10)
        volume.observe(*QUIET)
        volume.close()
        self.assertIn("не трогаю", self.notes[0])
        self.assertEqual((self.done(), self.marks()), ([], []))

    def test_failed_change_restored(self):
        """Подстройка не вышла: сказать один раз, прежняя громкость - на месте."""
        self.fake.control("mic", volume=0.4, fail=["volume 0.56"])
        volume = self.volume()
        volume.observe(*QUIET)
        volume.reader.join(10)
        self.assertIn("громкость входа не изменить", self.notes[0])
        self.assertEqual((self.fake.controls("mic")["volume"], self.marks()), (0.4, []))

    def test_other_machine_unavailable(self):
        with mock.patch("bormotograf.system.remote.helper", side_effect=SystemExit("нет связи")):
            volume = self.volume(host="laptop")
        volume.observe(*QUIET)
        self.assertEqual(self.notes, ["--mic-gain system: громкость входа не подстроить: нет связи"])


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
