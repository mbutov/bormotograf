"""Разбор журнала на фразы в помощнике (native/bormotograf/src/ear) - на готовом журнале.

Нарезчиков два: в помощнике - для фонового процесса, stt.Segmenter - для `voices --add`, пока он на Python.
Здесь - что фразы у них одинаковые. Разбор вместе с захватом и подписками - test_hub.py.
"""

import tempfile
import time
import unittest

import numpy as np

from bormotograf.voice import stt
from tests import journalwriter
from tests.earprocess import Ear
from tests.room import Room
from tests.signals import bursts

R = stt.RATE


def heard(signal, begin, out=None, **options):
    """События разбора готового журнала микрофона: [(вид, значение, звук)]; out - звук выхода."""
    events = []
    with tempfile.TemporaryDirectory() as tmp:
        paths = {}
        for name, sound in (("mic", signal), ("out", out)):
            if sound is None:
                continue
            paths[name] = f"{tmp}/{name}"
            writer = journalwriter.Writer(paths[name])
            for k in range(0, len(sound) - stt.FRAME + 1, stt.FRAME):
                writer.write(sound[k:k + stt.FRAME], begin + (k + stt.FRAME) / R)
            writer.close()
        ear = Ear(paths["mic"], lambda *event: events.append(event), **options)
        ear.state(paths.get("out"), False, False)
        ear.listen()
        ear.finish()
        assert ear.exit_code() == 0
    return events


def phrases(events):
    return [(value, sound) for kind, value, sound in events if kind == "phrase"]


def speech(seed):
    """Минута звука: "фразы" разной длины и громкости с паузами, в шуме, громкость которого меняется."""
    rng = np.random.default_rng(seed)
    total = 60
    out = rng.normal(0, 1, total * R) * np.repeat(10 ** (rng.uniform(-75, -45, total // 10) / 20), 10 * R)
    at = 1.0
    while at < total - 12:
        length = rng.choice([0.1, 0.4, 1.0, 3.0, 10.0])
        out += bursts([at], total, level=10 ** (rng.uniform(-45, -10) / 20), length_s=length, seed=int(at * 10))
        at += length + rng.uniform(0.2, 3.0)
    return out.astype(np.float32)


class SameAsSegmenterTest(unittest.TestCase):
    def test_same_phrases(self):
        for seed, gain, typing in ((1, False, False), (2, True, False), (3, True, True), (4, False, True)):
            with self.subTest(seed=seed, gain=gain, typing=typing):
                signal = np.round(speech(seed) * 32767).clip(-32767, 32767) / 32768  # как в журнале
                signal = signal.astype(np.float32)
                begin = time.time() - len(signal) / R
                now, expected, talking = [begin], [], []
                seg = stt.Segmenter(lambda t, sound, found=expected: found.append((t, sound)),
                                    clock=lambda now=now: now[0], typing=typing, gain=gain,
                                    on_speech=talking.append)
                for k in range(0, len(signal) - stt.FRAME + 1, stt.FRAME):
                    now[0] = begin + (k + stt.FRAME) / R
                    seg.push(signal[k:k + stt.FRAME])
                seg.flush()
                events = heard(signal * np.float32(32768 / 32767), begin, gain=gain, typing=typing)
                found = phrases(events)
                self.assertGreater(len(expected), 5)
                self.assertEqual([len(sound) for _, sound in found], [len(sound) for _, sound in expected])
                self.assertEqual([value for kind, value, _ in events if kind == "speech"], talking)
                for (value, sound), (started, whole) in zip(found, expected, strict=True):
                    self.assertAlmostEqual(value["started"], started, delta=0.002)
                    whole = stt.normalize(whole) if gain else whole
                    self.assertLess(np.max(np.abs(sound - whole)), 2e-3)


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
        self.assertLess(value["level"], stt.GAIN_TARGET_DB + 10)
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
