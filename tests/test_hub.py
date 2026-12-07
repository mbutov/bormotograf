"""Звук в фоновом процессе: журнал, подписки, отсев эха - на подменном захвате."""

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from bormotograf import hub, journal, stt


def bursts(starts, total_s, level=0.3, length_s=0.6, seed=0):
    """Сигнал: шум-тишина и "фразы" шума с огибающей, по началам starts."""
    rng = np.random.default_rng(seed)
    out = rng.normal(0, 0.0005, int(total_s * stt.RATE)).astype(np.float32)
    for s in starts:
        a, n = int(s * stt.RATE), int(length_s * stt.RATE)
        env = np.abs(np.sin(np.linspace(0, 6 * np.pi, n))) * level  # слоги - меняющаяся громкость
        out[a:a + n] += (rng.normal(0, 1, n) * env).astype(np.float32)
    return out


class FakeCapture:
    """Как процесс захвата: пишет заданный сигнал в журнал в реальном времени."""

    signals = {}
    fail = None
    opened = []

    def __init__(self, kind, spec, host, path):
        self.kind, self.path = kind, path
        self.stop = threading.Event()
        self.closed = False
        FakeCapture.opened.append(self)
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        if FakeCapture.fail:
            journal.fail(self.path, FakeCapture.fail)
            return
        writer = journal.Writer(self.path, f"fake {self.kind}")
        signal = FakeCapture.signals[self.kind]
        t0 = time.time()
        for i in range(0, len(signal) - stt.FRAME + 1, stt.FRAME):
            if self.stop.is_set():
                break
            writer.write(signal[i:i + stt.FRAME])
            delay = t0 + (i + stt.FRAME) / stt.RATE - time.time()
            if delay > 0:
                time.sleep(delay)
        while not self.stop.is_set():  # тишина, пока не закроют
            writer.write(np.zeros(stt.FRAME, dtype=np.float32))
            time.sleep(stt.FRAME / stt.RATE)
        writer.close()

    def alive(self):
        return self.thread.is_alive()

    def close(self):
        self.closed = True
        self.stop.set()
        self.thread.join(2)


class JournalTest(unittest.TestCase):
    def test_write_read_and_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = journal.Writer(Path(tmp) / "mic", "тест")
            t0 = time.time()
            signal = np.linspace(-0.5, 0.5, stt.RATE * 2).astype(np.float32)
            for i in range(0, len(signal), stt.FRAME):
                w.write(signal[i:i + stt.FRAME])
            r = journal.Reader(Path(tmp) / "mic")
            data = r.read(10 * stt.RATE)
            self.assertEqual(len(data), len(signal))
            self.assertLess(np.max(np.abs(data - signal)), 1e-3)
            self.assertAlmostEqual(r.time_of(0), t0, delta=0.5)
            window = r.audio(r.time_of(stt.RATE), r.time_of(stt.RATE) + 0.5)
            self.assertEqual(len(window), stt.RATE // 2)
            self.assertEqual(r.info()["name"], "тест")
            w.close()
            self.assertTrue(r.ended())


class HubTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        patcher = mock.patch.object(journal, "root", return_value=Path(self.tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)
        FakeCapture.signals, FakeCapture.fail, FakeCapture.opened = {}, None, []
        self.playback = False
        self.hub = hub.Hub(lambda samples, asr: f"фраза {len(samples) * 10 // stt.RATE / 10:.1f}",
                           lambda start, end: self.playback, FakeCapture)
        self.addCleanup(self.hub.close)
        self.events = []
        self.got = threading.Condition()

    def send(self, event):
        with self.got:
            self.events.append(event)
            self.got.notify_all()

    def wait_events(self, seconds):
        time.sleep(seconds)
        with self.got:
            return list(self.events)

    def test_mic_phrases_delivered_and_device_closed(self):
        FakeCapture.signals = {"mic": bursts([0.5, 1.8], 3.0)}
        sid, names = self.hub.subscribe([("mic", None, None)], self.send)
        self.assertEqual(names, {"mic": "fake mic"})
        events = self.wait_events(4)
        self.assertEqual([e["who"] for e in events], ["mic", "mic"])
        self.assertLess(events[0]["t"], events[1]["t"])
        self.hub.unsubscribe(sid)
        self.assertTrue(FakeCapture.opened[0].closed)  # микрофон закрыт без подписчиков
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [])  # журнал звука удалён

    def test_echo_of_out_in_mic_dropped(self):
        out = bursts([0.5, 1.8], 3.0, seed=1)
        delay = int(0.12 * stt.RATE)
        mic = np.concatenate([np.zeros(delay, np.float32), out[:-delay] * 0.4]) + bursts([], 3.0, seed=2)
        FakeCapture.signals = {"out": out, "mic": mic.astype(np.float32)}
        self.hub.subscribe([("out", None, None), ("mic", None, None)], self.send)
        events = self.wait_events(4)
        self.assertEqual([e["who"] for e in events], ["out", "out"])  # эхо в микрофоне отсеяно

    def test_own_speech_with_out_kept(self):
        FakeCapture.signals = {"out": bursts([0.4], 3.0, seed=1), "mic": bursts([1.6], 3.0, seed=3)}
        self.hub.subscribe([("out", None, None), ("mic", None, None)], self.send)
        events = self.wait_events(4)
        self.assertEqual(sorted(e["who"] for e in events), ["mic", "out"])

    def test_agent_voice_dropped(self):
        FakeCapture.signals = {"mic": bursts([0.5], 2.0)}
        self.playback = True
        self.hub.subscribe([("mic", None, None)], self.send)
        self.assertEqual(self.wait_events(3), [])

    def test_device_error(self):
        FakeCapture.fail = "нет устройства 'usb'"
        with self.assertRaises(SystemExit) as caught:
            self.hub.subscribe([("mic", "usb", None)], self.send)
        self.assertIn("usb", str(caught.exception))
        self.assertFalse(self.hub.listening())


if __name__ == "__main__":
    unittest.main()
