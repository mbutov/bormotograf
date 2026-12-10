"""Нарезчик фраз по паузам."""

import unittest

import numpy as np

from bormotograf import stt


def cut(signal, typing=False):
    phrases, now = [], [0.0]
    seg = stt.Segmenter(lambda started, samples: phrases.append((started, started + len(samples) / stt.RATE)),
                        clock=lambda: now[0], typing=typing)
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
