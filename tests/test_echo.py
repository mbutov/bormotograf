"""Подавитель эха на дорожке микрофона записи: python -m unittest discover -s tests

Отсев фраз, повторяющих собеседника, - native/bormotograf/src/voice/recording/repeats.rs.
"""
import unittest

import numpy as np

from tests.canceller import recording
from tests.signals import RATE, level_db, voiced


class CancelEchoTest(unittest.TestCase):
    """Дорожка микрофона записи bormo record очищается от звука собеседников."""

    def test_echo_removed_user_kept(self):
        out = voiced([0.5, 1.5, 2.5, 3.5, 4.5], 6.0, 120, seed=4)
        delay = int(0.05 * RATE)
        mic = np.zeros_like(out)
        mic[delay:] = out[:-delay] * 0.3  # эхо из динамиков
        user = voiced([5.2], 6.0, 210, level=0.1, seed=5)
        clean = recording(mic + user, out)
        a, b = int(3.0 * RATE), int(4.8 * RATE)  # только эхо
        self.assertLess(level_db(clean[a:b]), level_db(mic[a:b]) - 10)
        c = int(5.3 * RATE)  # пользователь
        self.assertGreater(level_db(clean[c:c + 4000]), level_db(user[c:c + 4000]) - 6)

    def test_headphones_user_kept(self):
        """Наушники: эха нет, подавитель после прогрева не трогает голос с первой фразы (#122)."""
        out = voiced([0.5, 1.5, 2.5], 4.0, 120, seed=4)
        mic = voiced([0.3, 2.0], 4.0, 210, level=0.1, seed=5)  # эха нет
        clean = recording(mic, out)
        for t in (0.3, 2.0):
            a, b = int((t + 0.05) * RATE), int((t + 0.5) * RATE)
            self.assertGreater(level_db(clean[a:b]), level_db(mic[a:b]) - 4, t)

    def test_long_record(self):
        """Длина любая, эхо вычитается по всей записи."""
        n = 32 * RATE + 77
        out = np.random.default_rng(1).normal(0, 0.1, n).astype(np.float32)
        delay = int(0.05 * RATE)
        mic = np.zeros_like(out)
        mic[delay:] = out[:-delay] * 0.3
        clean = recording(mic, out)
        self.assertEqual(len(clean), n)
        for second in (1, 16, 31):
            part = slice(second * RATE, (second + 1) * RATE)
            self.assertLess(level_db(clean[part]), level_db(mic[part]) - 20, second)

    def test_silent_out_unchanged(self):
        mic = voiced([0.8, 2.0], 3.0, 210, seed=5)
        np.testing.assert_array_equal(recording(mic, np.zeros_like(mic)), mic)


if __name__ == "__main__":
    unittest.main()
