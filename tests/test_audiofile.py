"""Чтение файлов помощником без моделей: всё, что в файле есть, и в том порядке, в котором играется."""

import unittest

import golden
import numpy as np

from tests import audiofiles
from tests.signals import RATE

AUDIO = golden.FOLDER / "audio"
MAX_LENGTH_DIFF_S = 0.05
MIN_CORRELATION = 0.9  # кодеки разные
SEARCH_S = 0.1


def similarity(sound, phrase, start_s):
    """Наибольшая корреляция фразы со звуком, который начинается около start_s."""
    best = 0.0
    for lag in range(int(-SEARCH_S * RATE), int(SEARCH_S * RATE)):
        start = int(start_s * RATE) + lag
        if start < 0:
            continue
        part = sound[start:start + len(phrase)]
        same = phrase[:len(part)]
        best = max(best, float(np.dot(part, same) / np.sqrt(np.dot(part, part) * np.dot(same, same) + 1e-12)))
    return best


class WholeFileTest(unittest.TestCase):
    def setUp(self):
        self.phrase = audiofiles.decode(AUDIO / "mono-16k.wav", 0)

    def check(self, name, seconds, phrase_at_s, silent_match_at_s):
        sound = audiofiles.decode(AUDIO / name, 0)
        self.assertAlmostEqual(len(sound) / RATE, seconds, delta=MAX_LENGTH_DIFF_S)
        self.assertGreater(similarity(sound, self.phrase, phrase_at_s), MIN_CORRELATION)
        self.assertLess(similarity(sound, self.phrase, silent_match_at_s), MIN_CORRELATION / 2)

    def test_joined_ogg(self):
        """Два потока Ogg подряд - фраза "a", за ней "b" (#259)."""
        self.check("joined.ogg", 5.84, phrase_at_s=0, silent_match_at_s=2.834)

    def test_edits_out_of_order(self):
        """Правки m4a: сначала конец файла (фраза "b"), потом начало ("a"), вырезанное не звучит (#258)."""
        self.check("montage.m4a", 6.0, phrase_at_s=3, silent_match_at_s=0)


if __name__ == "__main__":
    unittest.main()
