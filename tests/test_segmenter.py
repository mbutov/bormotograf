"""Нарезчик фраз по паузам."""

import unittest

import numpy as np

from bormotograf.voice import stt


def cut(signal, typing=False, gain=False):
    phrases, now = [], [0.0]
    seg = stt.Segmenter(lambda started, samples: phrases.append((started, started + len(samples) / stt.RATE)),
                        clock=lambda: now[0], typing=typing, gain=gain)
    for i in range(0, len(signal) - stt.FRAME + 1, stt.FRAME):
        now[0] = (i + stt.FRAME) / stt.RATE
        seg.push(signal[i:i + stt.FRAME])
    seg.flush()
    return phrases


def noise(total_s, seed=0):
    return np.random.default_rng(seed).normal(0, 0.001, int(total_s * stt.RATE)).astype(np.float32)


def speech(x, start_s, length_s, seed=1):
    a, n = int(start_s * stt.RATE), int(length_s * stt.RATE)
    x[a:a + n] += np.random.default_rng(seed).normal(0, 0.1, n).astype(np.float32)


class SegmenterTest(unittest.TestCase):
    def test_speech_start_and_end_reported(self):
        """Начало и конец речи - до того, как фраза отрезана (MCP listen ждёт конца реплики, #45)."""
        events, now = [], [0.0]
        seg = stt.Segmenter(lambda started, samples: events.append("фраза"), clock=lambda: now[0],
                            on_speech=lambda active: events.append(active))
        x = noise(6.0)
        speech(x, 2.0, 1.0)
        for i in range(0, len(x) - stt.FRAME + 1, stt.FRAME):
            now[0] = (i + stt.FRAME) / stt.RATE
            seg.push(x[i:i + stt.FRAME])
        self.assertEqual(events, [True, "фраза", False])

    def test_short_word_kept(self):
        x = noise(5.0)
        speech(x, 3.0, 0.25)  # "Да."
        self.assertEqual(len(cut(x)), 1)

    def test_speech_on_steady_noise(self):
        # собеседник из машины: ровный шум всего на 6-8 дБ тише речи
        rng = np.random.default_rng(3)
        x = rng.normal(0, 0.05, 12 * stt.RATE).astype(np.float32)
        for start in (2.0, 6.0):
            a, n = int(start * stt.RATE), int(1.5 * stt.RATE)
            x[a:a + n] += rng.normal(0, 0.12, n).astype(np.float32)
        starts = [a for a, b in cut(x) if a > 1.0]  # первая секунда - порог ещё не знает шума
        self.assertEqual(len(starts), 2)
        self.assertAlmostEqual(starts[0], 2.0, delta=0.4)
        self.assertAlmostEqual(starts[1], 6.0, delta=0.4)

    def test_typing_does_not_extend_phrase(self):
        x = noise(10.0)
        speech(x, 2.0, 1.5)
        for k in range(20):  # стук клавиш после фразы: щелчок в один кадр каждые 0.15 с
            a = int((3.6 + 0.15 * k) * stt.RATE)
            x[a:a + stt.FRAME // 2] += 0.2
        (_, usual_end), = cut(x)
        (_, typing_end), = cut(x, typing=True)
        self.assertGreater(usual_end, 6.0)  # щелчки продлевают фразу до конца стука
        self.assertLess(typing_end, 4.5)  # с typing - конец речи и паузы 0.6 с


def pink(total_s, db, seed=0):
    """Розовый шум (как в комнате): уровень кадров гуляет на 7-11 дБ, в отличие от белого."""
    n = int(total_s * stt.RATE)
    spec = np.fft.rfft(np.random.default_rng(seed).normal(size=n))
    spec[1:] /= np.sqrt(np.arange(1, len(spec)))
    spec[0] = 0
    x = np.fft.irfft(spec, n)
    return (x * 10 ** (db / 20) / np.sqrt(np.mean(x ** 2))).astype(np.float32)


def syllables(x, start_s, length_s, db, seed=1):
    """Речь: шум со слоговой огибающей, громкие кадры около db."""
    a, n = int(start_s * stt.RATE), int(length_s * stt.RATE)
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
        for x in (pink(30.0, -80), pink(30.0, -65, seed=3), np.zeros(30 * stt.RATE, np.float32)):
            self.assertEqual(cut(x, gain=True), [])

    def test_gain_limits(self):
        seg = stt.Segmenter(lambda *a: None, clock=lambda: 0.0, gain=True)
        for frame in pink(6.0, -62).reshape(-1, stt.FRAME):
            seg.push(frame)
        # до первой фразы - по громким кадрам потока, шум после усиления не выше GAIN_NOISE_CEIL_DB
        self.assertGreater(seg.gain_db, 10)
        floor = sorted(seg.history)[len(seg.history) // 5]
        self.assertLessEqual(floor + seg.gain_db, stt.GAIN_NOISE_CEIL_DB + 0.01)
        loud = stt.Segmenter(lambda *a: None, clock=lambda: 0.0, gain=True)
        for frame in pink(6.0, -20).reshape(-1, stt.FRAME):
            loud.push(frame)
        self.assertEqual(loud.gain_db, 0.0)  # громкий вход не трогается
        silent = stt.Segmenter(lambda *a: None, clock=lambda: 0.0, gain=True)
        for frame in np.zeros((200, stt.FRAME), np.float32):
            silent.push(frame)
        self.assertEqual(silent.gain_db, stt.GAIN_MAX_DB)


class NormalizeTest(unittest.TestCase):
    def test_quiet_phrase_raised_loud_untouched(self):
        x = np.zeros(stt.FRAME * 33, np.float32)
        syllables(x, 0.0, 0.99, -55)
        raised = stt.normalize(x)
        self.assertAlmostEqual(stt.loud_db([stt.level_db(f) for f in raised.reshape(-1, stt.FRAME)]),
                               stt.GAIN_TARGET_DB, delta=0.5)
        loud = np.zeros(stt.RATE, np.float32)
        syllables(loud, 0.0, 1.0, -15)
        self.assertIs(stt.normalize(loud).dtype, np.dtype(np.float32))
        np.testing.assert_array_equal(stt.normalize(loud), loud)

    def test_gain_and_peak_limited(self):
        x = np.zeros(stt.RATE, np.float32)
        syllables(x, 0.0, 1.0, -90)
        self.assertAlmostEqual(float(np.max(np.abs(stt.normalize(x)))) / float(np.max(np.abs(x))),
                               10 ** (stt.GAIN_MAX_DB / 20), delta=0.1)
        click = np.full(stt.RATE, 1e-4, np.float32)
        click[100] = 0.5  # щелчок на тихом фоне: поднять, но без перегруза
        self.assertLessEqual(float(np.max(np.abs(stt.normalize(click)))), stt.PEAK_LIMIT + 1e-6)
        self.assertEqual(len(stt.normalize(np.zeros(100, np.float32))), 100)


if __name__ == "__main__":
    unittest.main()
