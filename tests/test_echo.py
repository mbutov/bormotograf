"""Отсев эха в записи по дорожкам: python -m unittest discover -s tests"""
import unittest

import numpy as np

from bormotograf.transcribe import drop_echo

RATE = 16000


def bursts(seed, seconds=3.0):
    """Шум со слогами: громкость меняется каждые 0,15-0,4 с."""
    rng = np.random.default_rng(seed)
    out, n = [], int(seconds * RATE)
    while sum(map(len, out)) < n:
        out.append(rng.standard_normal(int(rng.uniform(0.15, 0.4) * RATE)) * rng.choice([0.01, 0.3]))
    return np.concatenate(out)[:n].astype(np.float32)


class EchoTest(unittest.TestCase):
    def setUp(self):
        self.out = bursts(1)
        self.theirs = [(0.0, 3.0, "Привет, занимался задачей")]

    def test_echo_with_other_words_is_dropped(self):
        lag = int(0.08 * RATE)
        mic = np.concatenate([np.zeros(lag, np.float32), self.out[:-lag]]) * 0.2
        self.assertEqual(drop_echo([(0.0, 3.0, "привет занимался за дачей")], self.theirs, mic, self.out), [])
        self.assertEqual(drop_echo([(0.0, 3.0, "при вед за ним")], self.theirs, mic, self.out), [])

    def test_own_reply_with_same_words_is_kept(self):
        mic = bursts(2)
        mine = [(0.0, 3.0, "Кирилл, привет")]
        self.assertEqual(drop_echo(mine, [(0.0, 3.0, "Привет")], mic, self.out), mine)

    def test_without_audio_words_decide(self):
        self.assertEqual(drop_echo([(0.0, 3.0, "Привет")], [(0.0, 3.0, "Привет")]), [])


if __name__ == "__main__":
    unittest.main()
