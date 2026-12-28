"""Запись в macOS без ffmpeg (#113): файл PyAV, экран помощником, остановка."""

import importlib.util
import io
import sys
import tempfile
import textwrap
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from bormotograf.commands import avrecord, record

RATE = 48000
SETTINGS = {**record.DEFAULTS, "mix": True}


def nv12(width, height, value):
    return bytes([value]) * (width * height * 3 // 2)


# PyAV ставится только в macOS: им пишет запись bormo record только там (#232)
HAS_PYAV = importlib.util.find_spec("av") is not None


@unittest.skipUnless(HAS_PYAV, "PyAV - только в macOS")
class WriterTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.target = Path(self.dir.name) / "call.mkv"

    def write(self, videos, sounds, settings=SETTINGS):
        writer = avrecord.Writer(self.target, videos, sounds, settings, RATE)
        writer.start()
        return writer, writer.t0

    def read(self):
        import av

        with av.open(str(self.target)) as container:
            return [(s.type, s.metadata.get("title"), s) for s in container.streams], float(container.duration / 1e6)

    def test_tracks_titles_and_mix(self):
        writer, t0 = self.write([("0", 64, 36, 0, 0)], [("микрофон", None, "mic"), ("собеседники", None, "out")])
        writer.t0 = t0 = t0 - 1  # запись идёт уже секунду: кадры ниже - в прошлом
        writer.video_frame(0, t0 - 1, 64, 36, nv12(64, 36, 16))  # до начала записи - не берётся
        writer.video_frame(0, t0 + 0.1, 64, 36, nv12(64, 36, 100))
        writer.video_frame(0, t0 + 0.1, 64, 36, nv12(64, 36, 120))  # та же отметка - не берётся
        writer.video_frame(0, t0 + 0.3, 64, 36, nv12(64, 36, 200))
        mic, out = writer.sink(0), writer.sink(1)
        tone = np.sin(2 * np.pi * 440 * np.arange(RATE) / RATE).astype("<f4")
        for k in range(0, RATE, 4800):  # кусками, как от Feeder
            mic.sendall((0.1 * tone[k:k + 4800]).tobytes())
        out.sendall((0.2 * tone).tobytes())
        self.assertEqual(writer.frames_written(), 1)
        writer.close()
        writer.close()  # второй раз - ничего

        streams, _ = self.read()
        self.assertEqual([(kind, title) for kind, title, _ in streams],
                         [("video", "0"), ("audio", "микрофон"), ("audio", "собеседники"), ("audio", "вместе")])
        import av

        with av.open(str(self.target)) as container:
            frames = list(container.decode(video=0))
        self.assertEqual(len(frames), 3)  # два кадра и последний - повтором на момент остановки
        self.assertEqual((frames[0].width, frames[0].height), (64, 36))
        with av.open(str(self.target)) as container:
            mixed = np.concatenate([f.to_ndarray().ravel() for f in container.decode(audio=2)])
        level = float(np.sqrt(np.mean(mixed[4800:40000] ** 2)))
        self.assertAlmostEqual(level, 0.3 / np.sqrt(2), delta=0.03)  # как amix с normalize=0: сумма, 0.1 + 0.2

    def test_audio_only_no_mix_setting(self):
        writer, _ = self.write([], [("микрофон", None, "mic"), ("собеседники", None, "out")],
                               {**SETTINGS, "mix": False})
        writer.sink(0).sendall(np.zeros(RATE, dtype="<f4").tobytes())
        writer.close()
        streams, duration = self.read()
        self.assertEqual([title for _, title, _ in streams], ["микрофон", "собеседники"])
        self.assertAlmostEqual(duration, 1.0, delta=0.1)

    def test_existing_file_kept(self):
        self.target.write_bytes(b"old")
        with self.assertRaises(FileExistsError):
            avrecord.Writer(self.target, [], [("микрофон", None, "mic")], SETTINGS, RATE)
        self.assertEqual(self.target.read_bytes(), b"old")

    def test_after_close_ignored(self):
        writer, t0 = self.write([("0", 64, 36, 0, 0)], [("микрофон", None, "mic")])
        writer.close()
        writer.video_frame(0, t0 + 1, 64, 36, nv12(64, 36, 0))
        writer.sink(0).sendall(np.zeros(480, dtype="<f4").tobytes())


FAKE_HELPER = textwrap.dedent("""
    import struct, sys
    t = 0
    for k in range({frames}):
        sys.stdout.buffer.write(struct.pack("<IId", 4, 2, t + k * 0.05) + bytes(12))
    sys.stdout.flush()
    if {wait}:
        sys.stdin.read()
""")


class ScreenTest(unittest.TestCase):
    def screen(self, frames, wait, then=None):
        """Подменный помощник: frames кадров, потом ждёт stdin (wait) или выходит; then - следующие запуски."""
        writer = mock.Mock()
        first = [sys.executable, "-c", FAKE_HELPER.format(frames=frames, wait=wait)]
        later = [sys.executable, "-c", FAKE_HELPER.format(**then)] if then else first
        commands = iter([first])
        patch = mock.patch.object(avrecord.native, "screen_command", side_effect=lambda *_: next(commands, later))
        patch.start()
        self.addCleanup(patch.stop)
        retry = mock.patch.object(avrecord.Screen, "RETRY_S", 0.05)
        retry.start()
        self.addCleanup(retry.stop)
        return writer, avrecord.Screen(writer, 1, "0", 15)

    def wait_frames(self, writer, count):
        deadline = time.monotonic() + 5
        while writer.video_frame.call_count < count and time.monotonic() < deadline:
            time.sleep(0.02)

    def test_frames_to_writer_and_stop(self):
        writer, screen = self.screen(frames=2, wait=True)
        self.wait_frames(writer, 2)
        self.assertFalse(screen.failed())
        screen.stop()
        self.assertFalse(screen.failed())  # остановлен нами
        self.assertEqual(writer.video_frame.call_count, 2)
        index, _, width, height, data = writer.video_frame.call_args.args
        self.assertEqual((index, width, height, len(data)), (1, 4, 2, 12))

    def test_helper_ended_by_itself_is_failure(self):
        _, screen = self.screen(frames=0, wait=False)
        self.assertTrue(screen.ended.wait(5))
        self.assertTrue(screen.failed())
        screen.stop()

    def test_lost_screen_restarted(self):
        """Экран пропал после кадров (дисплей уснул): не сбой, помощник запускается снова, пока экран не вернётся."""
        writer, screen = self.screen(frames=1, wait=False, then={"frames": 2, "wait": True})
        self.wait_frames(writer, 3)
        self.assertFalse(screen.failed())
        screen.stop()
        self.assertEqual(writer.video_frame.call_count, 3)
        self.assertFalse(screen.failed())


class WaitTest(unittest.TestCase):
    def test_stop_request(self):
        self.assertEqual(avrecord.wait([], lambda: True), 0)

    def test_broken_screen_stops_with_error(self):
        broken = SimpleNamespace(display="1", failed=lambda: True)
        self.assertEqual(avrecord.wait([broken], lambda: False), 1)


class WithoutFfmpegTest(unittest.TestCase):
    def test_choice(self):
        with mock.patch.object(record, "MACOS", True), \
                mock.patch.object(record.native, "screen_supported", return_value=False):
            self.assertTrue(record.without_ffmpeg({"video": "none"}))  # только звук - ffmpeg не нужен
            self.assertFalse(record.without_ffmpeg({"video": "screens"}))  # macOS до 12.3
        with mock.patch.object(record, "MACOS", True), \
                mock.patch.object(record.native, "screen_supported", return_value=True):
            self.assertTrue(record.without_ffmpeg({"video": "desktop"}))
        with mock.patch.object(record, "MACOS", False):
            self.assertFalse(record.without_ffmpeg({"video": "none"}))



class FeederLagTest(unittest.TestCase):
    def test_silence_until_first_block_not_until_open(self):
        """Процесс захвата начинает писать позже открытия: тишина - по первому куску (звук не раньше видео)."""
        class Recorder:
            calls = 0

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def record(self, numframes):
                Recorder.calls += 1
                if Recorder.calls == 1:
                    time.sleep(0.4)  # процесс захвата только запускается: кусок готов через 0.4 с
                else:
                    time.sleep(numframes / RATE)
                return np.ones((numframes, 1), dtype=np.float32)

        device = SimpleNamespace(name="mic", recorder=lambda **_: Recorder())
        got = []
        sink = mock.MagicMock()
        sink.__enter__.return_value = sink
        sink.sendall.side_effect = got.append
        with mock.patch.object(record.Feeder, "started", time.monotonic()):
            feeder = record.Feeder(device, sink)
            time.sleep(0.6)
            feeder.close()
        samples = np.frombuffer(b"".join(got), dtype="<f4")
        silence = int(np.argmax(samples > 0)) / RATE
        self.assertAlmostEqual(silence, 0.3, delta=0.08)  # 0.4 с ожидания минус 0.1 с самого куска



class FeederDeviceFailureTest(unittest.TestCase):
    def test_device_failure_continues_with_silence(self):
        """Устройство отказало посреди записи: сообщение, дальше тишина до остановки, а не обрыв (#210)."""
        class Recorder:
            calls = 0

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def record(self, numframes):
                Recorder.calls += 1
                if Recorder.calls > 2:
                    # так StreamRecorder, когда помощник вышел с ошибкой
                    raise SystemExit("захват звука гарнитура прервался: устройство отказало: гарнитура: отключено")
                time.sleep(numframes / RATE)
                return np.ones((numframes, 1), dtype=np.float32)

        device = SimpleNamespace(name="гарнитура", recorder=lambda **_: Recorder())
        got = []
        sink = mock.MagicMock()
        sink.__enter__.return_value = sink
        sink.sendall.side_effect = got.append
        err = io.StringIO()
        with mock.patch.object(record.Feeder, "started", time.monotonic()), redirect_stderr(err):
            feeder = record.Feeder(device, sink)
            time.sleep(0.8)
            feeder.close()
        self.assertIsInstance(feeder.error, SystemExit)
        self.assertIn("гарнитура: устройство отказало", err.getvalue())
        samples = np.frombuffer(b"".join(got), dtype="<f4")
        self.assertGreater(len(samples), 0.6 * RATE)  # тишина шла и после отказа, в темпе записи
        self.assertEqual(float(samples[-RATE // 10:].max()), 0.0)


if __name__ == "__main__":
    unittest.main()
