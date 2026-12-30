"""Разбор журнала на фразы в помощнике (native/bormotograf/src/ear) - на готовом журнале.

Где кончается фраза - test_segmenter.py, разбор вместе с захватом и подписками - test_hub.py.
"""

import time
import unittest

import numpy as np

from tests.earprocess import heard, phrases
from tests.room import Room
from tests.signals import RATE as R
from tests.signals import bursts


class EarTest(unittest.TestCase):
    def test_echo_of_out(self):
        """Звук выхода в микрофоне - эхо, речь пользователя после него - фраза."""
        out = bursts([0.5, 1.8, 3.0], 8.0, seed=1)
        mic = Room(coupling=0.3).mic(out, bursts([5.5], 8.0, seed=3))
        found = phrases(heard(mic, time.time() - 8, out))
        spoken = [value for value, _ in found if not value["echo"]]
        self.assertEqual(len(spoken), 1, found)
        for value, sound in found:
            self.assertEqual(len(sound) == 0, value["echo"])

    def test_level_and_first_sample(self):
        signal = bursts([2.0], 5.0, level=0.1)
        (value, sound), = phrases(heard(signal, time.time() - 5, gain=True))
        self.assertAlmostEqual(value["first"] / R, 1.7, delta=0.1)  # с запасом до начала речи
        self.assertAlmostEqual(value["peak"], float(np.max(np.abs(signal))), delta=0.001)
        self.assertLess(value["level"], -16)
        self.assertGreater(float(np.max(np.abs(sound))), 0)

    def test_silent_told_once(self):
        zeros = np.zeros(5 * R, dtype=np.float32)
        begin = time.time() - 5
        self.assertEqual([k for k, *_ in heard(zeros, begin, silent_s=2)].count("silent"), 1)
        self.assertNotIn("silent", [k for k, *_ in heard(zeros, begin)])
        zeros[R] = 0.001
        self.assertNotIn("silent", [k for k, *_ in heard(zeros, begin, silent_s=2)])


if __name__ == "__main__":
    unittest.main()
