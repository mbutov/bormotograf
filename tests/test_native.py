"""Помощник bormo-native (#104): подменный помощник, звук выхода в macOS без BlackHole."""

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from bormotograf import audio, native

HELPER = """#!{python}
# подменный bormo-native: тот же протокол - float32 моно в stdout, пока открыт stdin
import struct, sys, threading
args = sys.argv[1:]
if args[:2] == ["supports", "tap"]:
    sys.exit(0 if "{mode}" != "old" else 1)
if args[:1] == ["tap"]:
    if "{mode}" == "fail":
        print("bormo-native: создание tap: ошибка Core Audio '!obj'", file=sys.stderr, flush=True)
        sys.exit(1)
    rate = int(args[args.index("--rate") + 1])
    open(sys.argv[0] + ".rate", "w").write(str(rate))
    closed = threading.Event()
    threading.Thread(target=lambda: (sys.stdin.read(), closed.set()), daemon=True).start()
    print("# bormo-native: звук выхода через process tap", file=sys.stderr, flush=True)
    n = 0
    while not closed.is_set():
        block = [((n + i) % 100) / 100 for i in range(rate // 100)]
        n += len(block)
        try:
            sys.stdout.buffer.write(struct.pack("<%df" % len(block), *block))
            sys.stdout.flush()
        except BrokenPipeError:
            break
        closed.wait(0.005)
    open(sys.argv[0] + ".closed", "w").write("1")
"""


@unittest.skipIf(sys.platform == "win32", "подменный помощник - скрипт с #!")
class HelperTest(unittest.TestCase):
    def helper(self, mode="ok"):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "bormo-native"
        path.write_text(HELPER.replace("{python}", sys.executable).replace("{mode}", mode), encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
        patcher = mock.patch.dict(os.environ, {"BORMO_NATIVE": str(path)})
        patcher.start()
        self.addCleanup(patcher.stop)
        native.tap_supported.cache_clear()
        self.addCleanup(native.tap_supported.cache_clear)
        return path

    def test_stream_read_and_helper_stopped(self):
        path = self.helper()
        self.assertTrue(native.tap_supported())
        device = native.TapDevice()
        with device.recorder(samplerate=48000, channels=1, blocksize=512) as rec:
            first = rec.record(numframes=1440)
            second = rec.record(numframes=1440)
        self.assertEqual(path.with_suffix(".rate").read_text(), "48000")
        self.assertEqual((first.dtype, first.shape), (np.float32, (1440, 1)))  # как у soundcard
        self.assertAlmostEqual(float(first[1, 0]), 0.01, places=6)
        self.assertAlmostEqual(float(second[0, 0]), (1440 % 100) / 100, places=6)  # поток без пропусков
        self.assertTrue(path.with_suffix(".closed").exists())  # закрытый stdin - помощник закончил сам

    def test_frames_from_tap(self):
        self.helper()
        stop = __import__("threading").Event()
        frames = audio.frames(native.TapDevice(), stop, rate=16000, block=480)
        got = [next(frames) for _ in range(3)]
        stop.set()
        frames.close()
        self.assertEqual([len(f) for f in got], [480, 480, 480])

    def test_failure_reported(self):
        self.helper("fail")
        with self.assertRaises(SystemExit) as caught, native.TapDevice().recorder(samplerate=16000) as rec:
            rec.record(numframes=480)
        self.assertIn("'!obj'", str(caught.exception))

    def test_old_macos_not_supported(self):
        self.helper("old")
        self.assertFalse(native.tap_supported())

    def test_off_and_missing(self):
        with mock.patch.dict(os.environ, {"BORMO_NATIVE": "off"}):
            native.tap_supported.cache_clear()
            self.assertIsNone(native.path())
            self.assertFalse(native.tap_supported())
        native.tap_supported.cache_clear()


class LoopbackTest(unittest.TestCase):
    """audio.loopback в macOS: выход на BlackHole - с него, иначе - помощник, без него - подсказка."""

    def setUp(self):
        self.speakers = mock.Mock(id=77)
        self.speakers.name = "Mac mini Speakers"
        self.blackhole = mock.Mock(id=90, isloopback=False)
        self.blackhole.name = "BlackHole 2ch"
        sc = mock.Mock(default_speaker=lambda: self.speakers, all_speakers=lambda: [self.speakers, self.blackhole],
                       all_microphones=lambda include_loopback=False: [self.blackhole])
        for patcher in (mock.patch.object(audio, "_sc", return_value=sc),
                        mock.patch.object(sys, "platform", "darwin"),
                        mock.patch.dict(os.environ, {}, clear=False)):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("BORMO_SPEAKER", None)

    def test_tap_when_supported(self):
        with mock.patch.object(native, "tap_supported", return_value=True):
            self.assertIsInstance(audio.loopback(), native.TapDevice)

    def test_blackhole_output_kept(self):
        with mock.patch.object(native, "tap_supported", return_value=True):
            self.assertIs(audio.loopback("BlackHole"), self.blackhole)

    def test_hint_without_helper(self):
        with mock.patch.object(native, "tap_supported", return_value=False), self.assertRaises(SystemExit) as caught:
            audio.loopback()
        self.assertIn("BlackHole", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
