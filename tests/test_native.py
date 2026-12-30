"""Помощник bormotograf (#104): подменный помощник, звук выхода в macOS без BlackHole."""

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from bormotograf.core import helper, models  # noqa: F401 - до подмены sys.platform: urllib в macOS импортирует своё
from bormotograf.system import audio, native

HELPER = """#!{python}
# подменный помощник: тот же протокол - float32 моно в stdout, пока открыт stdin
import struct, sys, threading
args = sys.argv[1:]
if args[:2] == ["supports", "tap"]:
    sys.exit(0)
if args[:1] == ["tap"]:
    if "{mode}" == "fail":
        print("помощник: создание tap: ошибка Core Audio '!obj'", file=sys.stderr, flush=True)
        sys.exit(1)
    rate = int(args[args.index("--rate") + 1])
    open(sys.argv[0] + ".rate", "w").write(str(rate))
    closed = threading.Event()
    threading.Thread(target=lambda: (sys.stdin.read(), closed.set()), daemon=True).start()
    print("# помощник: звук выхода через process tap", file=sys.stderr, flush=True)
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
        path = Path(tmp.name) / "bormotograf"
        path.write_text(HELPER.replace("{python}", sys.executable).replace("{mode}", mode), encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
        # приложение из подменного помощника не собирать: в macOS оно заменило бы настоящее в ~/Library
        for patcher in (mock.patch.dict(os.environ, {"BORMO_NATIVE": str(path)}),
                        mock.patch.object(native, "app", return_value=None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        native.supports.cache_clear()
        self.addCleanup(native.supports.cache_clear)
        return path

    def test_stream_read_and_helper_stopped(self):
        path = self.helper()
        device = native.TapDevice()
        with device.recorder(samplerate=48000, channels=1, blocksize=512) as rec:
            first = rec.record(numframes=1440)
            second = rec.record(numframes=1440)
        self.assertEqual(path.with_suffix(".rate").read_text(), "48000")
        self.assertEqual((first.dtype, first.shape), (np.float32, (1440, 1)))  # как у soundcard
        self.assertAlmostEqual(float(first[1, 0]), 0.01, places=6)
        self.assertAlmostEqual(float(second[0, 0]), (1440 % 100) / 100, places=6)  # поток без пропусков
        self.assertTrue(path.with_suffix(".closed").exists())  # закрытый stdin - помощник закончил сам

    def test_failure_reported(self):
        self.helper("fail")
        with self.assertRaises(SystemExit) as caught, native.TapDevice().recorder(samplerate=16000) as rec:
            rec.record(numframes=480)
        self.assertIn("'!obj'", str(caught.exception))

    def test_off_and_missing(self):
        with mock.patch.dict(os.environ, {"BORMO_NATIVE": "off"}):
            native.supports.cache_clear()
            self.assertIsNone(native.path())
            self.assertFalse(native.supports("tap"))
        native.supports.cache_clear()


class LoopbackTest(unittest.TestCase):
    def test_tap_when_supported(self):
        """macOS 14.2+: звук выхода пишет process tap, устройства у него нет."""
        with mock.patch.object(audio.helper, "ask", return_value={"tap": True}):
            self.assertIsInstance(audio.loopback(), native.TapDevice)


class AppTest(unittest.TestCase):
    """Программа Бормотограф.app - у помощника (macos/app.rs), от её имени - то, чему нужны разрешения (#110)."""

    def setUp(self):
        native.app.cache_clear()
        self.addCleanup(native.app.cache_clear)

    def hosted(self, answer, platform="darwin"):
        done = mock.Mock(stdout=answer)
        with mock.patch.object(native.sys, "platform", platform), mock.patch.object(helper, "run", return_value=done), \
                mock.patch.object(native, "path", return_value="помощник"):
            return native.hosted(["ffmpeg", "-i", "x"])

    def test_hosted(self):
        self.assertEqual(self.hosted("/x/Бормотограф\n".encode()), ["/x/Бормотограф", "host", "--", "ffmpeg", "-i", "x"])

    def test_not_built(self):
        self.assertEqual(self.hosted(b"\n"), ["ffmpeg", "-i", "x"])

    def test_other_system(self):
        self.assertEqual(self.hosted(b"/x\n", "linux"), ["ffmpeg", "-i", "x"])


@unittest.skipIf(sys.platform == "win32", "только macOS: в Windows нет SIGKILL")
class KillHostedTest(unittest.TestCase):
    """Зависший ffmpeg под host -> host: снимаются все потомки, не только дети (#110)."""

    def test_whole_tree_killed(self):
        ps = "  10     1\n  11    10\n  12    11\n  13    12\n  20     1\n  21    20\n"
        proc = mock.Mock(pid=11)
        with mock.patch.object(native.sys, "platform", "darwin"), \
                mock.patch.object(native.subprocess, "run", return_value=mock.Mock(stdout=ps)), \
                mock.patch.object(native.os, "kill") as kill:
            native.kill_hosted(proc)
        self.assertEqual([c.args[0] for c in kill.call_args_list], [12, 13])
        proc.kill.assert_called_once()


class MicRecorderTest(unittest.TestCase):
    """Вход пишет помощник (`bormotograf mic`, #232); в macOS вне приложения - от имени Бормотограф.app,
    разрешение на микрофон - у него (#111)."""

    def setUp(self):
        self.helper = Path("/env/bormotograf_native/bormotograf")
        self.app = "/x/Бормотограф.app/Contents/MacOS/bn"
        for patcher in (mock.patch.object(native.sys, "platform", "darwin"),
                        mock.patch.object(helper, "path", return_value=self.helper),
                        mock.patch.object(native, "app", return_value=self.app)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def command(self, device, raw=False):
        recorder = device.recorder(samplerate=16000, raw=raw)
        self.assertIsInstance(recorder, native.StreamRecorder)
        return recorder.cmd

    def test_mac_mic_from_app(self):
        self.assertEqual(self.command(audio.Device("73", "HECATE")),
                         [self.app, "host", "--", str(self.helper), "mic", "--device", "73", "--rate", "16000"])

    def test_in_app_or_elsewhere_as_is(self):
        native.app.return_value = None
        self.assertEqual(self.command(audio.Device("73", "HECATE")),
                         [str(self.helper), "mic", "--device", "73", "--rate", "16000"])

    def test_loopback_and_raw_flags(self):
        native.app.return_value = None
        out = audio.Device("{0.0.0}.{a}", "Динамики", isloopback=True)
        self.assertEqual(self.command(out, raw=True)[-1], "--loopback")  # RAW - только у микрофона
        self.assertEqual(self.command(audio.Device("{0.0.1}.{b}", "Микрофон"), raw=True)[-1], "--raw")

    def test_follow_default_flag(self):
        native.app.return_value = None
        out = audio.Device("a.monitor", "Monitor of a", isloopback=True, follow_default=True)
        self.assertEqual(self.command(out)[-2:], ["--loopback", "--follow-default"])

    def test_without_helper(self):
        helper.path.return_value = None
        with self.assertRaises(SystemExit) as caught:
            audio.Device("73", "HECATE").recorder(samplerate=16000)
        self.assertIn("bormotograf-native", str(caught.exception))


class PathTest(unittest.TestCase):
    """Помощник лежит в пакете bormotograf_native, а не в каталоге команд (#119)."""

    def setUp(self):
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("BORMO_NATIVE", None)

    def package(self, executable):
        return mock.patch.dict(sys.modules, {"bormotograf_native": mock.Mock(EXECUTABLE=executable)})

    def test_in_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "bormotograf"
            exe.write_bytes(b"")
            with self.package(exe):
                self.assertEqual(native.path(), exe)

    def test_package_without_executable(self):
        with tempfile.TemporaryDirectory() as tmp, self.package(Path(tmp) / "bormotograf"):
            self.assertIsNone(native.path())

    def test_no_package(self):
        with mock.patch.dict(sys.modules, {"bormotograf_native": None}):  # import даст ImportError
            self.assertIsNone(native.path())

    def test_override(self):
        os.environ["BORMO_NATIVE"] = "/dev/helper"
        self.assertEqual(native.path(), Path("/dev/helper"))
        os.environ["BORMO_NATIVE"] = "off"
        self.assertIsNone(native.path())


if __name__ == "__main__":
    unittest.main()
