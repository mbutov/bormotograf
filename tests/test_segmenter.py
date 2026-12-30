"""Нарезка звука на фразы по паузам (native/bormotograf/src/ear/segmenter.rs) - на готовом журнале микрофона."""

import time
import unittest

import numpy as np

from tests.earprocess import heard
from tests.signals import FRAME, RATE


def cut(signal, **options):
    """Начала и концы фраз, секунды от начала звука."""
    begin = time.time() - len(signal) / RATE
    starts = [(value["started"] - begin, value["count"] / RATE)
              for kind, value, _ in heard(signal, begin, **options) if kind == "phrase"]
    return [(start, start + seconds) for start, seconds in starts]


def noise(total_s, seed=0):
    return np.random.default_rng(seed).normal(0, 0.001, int(total_s * RATE)).astype(np.float32)


def speech(x, start_s, length_s, seed=1):
    a, n = int(start_s * RATE), int(length_s * RATE)
    x[a:a + n] += np.random.default_rng(seed).normal(0, 0.1, n).astype(np.float32)


class SegmenterTest(unittest.TestCase):
    def test_speech_start_and_end_reported(self):
        """Начало и конец речи - до того, как фраза отрезана (MCP listen ждёт конца реплики, #45)."""
        x = noise(6.0)
        speech(x, 2.0, 1.0)
        events = [value if kind == "speech" else kind for kind, value, _ in heard(x, time.time() - 6)
                  if kind in ("speech", "phrase")]
        self.assertEqual(events, [True, "phrase", False])

    def test_short_word_kept(self):
        x = noise(5.0)
        speech(x, 3.0, 0.25)  # "Да."
        self.assertEqual(len(cut(x)), 1)

    def test_speech_on_steady_noise(self):
        # собеседник из машины: ровный шум всего на 6-8 дБ тише речи
        rng = np.random.default_rng(3)
        x = rng.normal(0, 0.05, 12 * RATE).astype(np.float32)
        for start in (2.0, 6.0):
            a, n = int(start * RATE), int(1.5 * RATE)
            x[a:a + n] += rng.normal(0, 0.12, n).astype(np.float32)
        starts = [a for a, b in cut(x) if a > 1.0]  # первая секунда - порог ещё не знает шума
        self.assertEqual(len(starts), 2)
        self.assertAlmostEqual(starts[0], 2.0, delta=0.4)
        self.assertAlmostEqual(starts[1], 6.0, delta=0.4)

    def test_typing_does_not_extend_phrase(self):
        x = noise(10.0)
        speech(x, 2.0, 1.5)
        for k in range(20):  # стук клавиш после фразы: щелчок в один кадр каждые 0.15 с
            a = int((3.6 + 0.15 * k) * RATE)
            x[a:a + FRAME // 2] += 0.2
        (_, usual_end), = cut(x)
        (_, typing_end), = cut(x, typing=True)
        self.assertGreater(usual_end, 6.0)  # щелчки продлевают фразу до конца стука
        self.assertLess(typing_end, 4.5)  # с typing - конец речи и паузы 0.6 с


def pink(total_s, db, seed=0):
    """Розовый шум (как в комнате): уровень кадров гуляет на 7-11 дБ, в отличие от белого."""
    n = int(total_s * RATE)
    spec = np.fft.rfft(np.random.default_rng(seed).normal(size=n))
    spec[1:] /= np.sqrt(np.arange(1, len(spec)))
    spec[0] = 0
    x = np.fft.irfft(spec, n)
    return (x * 10 ** (db / 20) / np.sqrt(np.mean(x ** 2))).astype(np.float32)


def syllables(x, start_s, length_s, db, seed=1):
    """Речь: шум со слоговой огибающей, громкие кадры около db."""
    a, n = int(start_s * RATE), int(length_s * RATE)
    env = np.abs(np.sin(np.linspace(0, 8 * np.pi, n)))
    x[a:a + n] += (np.random.default_rng(seed).normal(0, 10 ** (db / 20), n) * env).astype(np.float32)


class QuietMicTest(unittest.TestCase):
    """Тихий микрофон (#59, #99): речь тише -50 дБ."""

    def test_quiet_speech_heard_with_gain(self):
        x = pink(16.0, -67)
        for k, start in enumerate((3.0, 7.0, 11.0)):
            syllables(x, start, 1.5, -54, seed=k)
        self.assertEqual(cut(x), [])  # без усиления - граница -50 дБ, речь не слышна
        phrases = cut(x, gain=True)
        self.assertEqual(len(phrases), 3)
        for (start, end), expected in zip(phrases, (3.0, 7.0, 11.0)):
            self.assertAlmostEqual(start, expected, delta=0.5)

    def test_quiet_noise_and_digital_silence_not_speech(self):
        for x in (pink(30.0, -80), pink(30.0, -65, seed=3), np.zeros(30 * RATE, np.float32)):
            self.assertEqual(cut(x, gain=True), [])


if __name__ == "__main__":
    unittest.main()
