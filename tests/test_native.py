"""Помощник bormotograf (#104): подменный помощник, звук выхода в macOS без BlackHole."""

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from bormotograf.system import audio, native

HELPER = """#!{python}
# подменный помощник: тот же протокол - float32 моно в stdout, пока открыт stdin
import struct, sys, threading
args = sys.argv[1:]
if args[:2] == ["supports", "tap"]:
    sys.exit(0 if "{mode}" != "old" else 1)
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
            native.supports.cache_clear()
            self.assertIsNone(native.path())
            self.assertFalse(native.tap_supported())
        native.supports.cache_clear()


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
        os.environ["BORMO_NATIVE_APP"] = "/x/Бормотограф.app/Contents/MacOS/bormotograf"  # как в фоновом процессе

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



@unittest.skipIf(sys.platform == "win32", "приложение - только macOS, блокировка через fcntl")
class AppTest(unittest.TestCase):
    """Бормотограф.app (#110): собирается из помощника, разрешения macOS получает оно."""

    def setUp(self):
        import plistlib
        import shutil

        self.plistlib = plistlib
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.helper = self.root / "bormotograf_native" / "bormotograf"
        self.helper.parent.mkdir()
        self.helper.write_bytes(b"helper v1")
        self.signed = []
        real_run = native.subprocess.run

        def run(cmd, *args, **kwargs):
            if cmd[0] == "/usr/bin/codesign":
                self.signed.append(Path(cmd[-1]).name)
                return None
            return real_run(cmd, *args, **kwargs)

        for patcher in (mock.patch.object(native.sys, "platform", "darwin"),
                        mock.patch.object(native, "path", return_value=self.helper),
                        mock.patch.object(native, "app_root", return_value=self.root / "support"),
                        mock.patch.object(native.subprocess, "run", side_effect=run)):
            patcher.start()
            self.addCleanup(patcher.stop)
        native.app.cache_clear()
        self.addCleanup(native.app.cache_clear)

    def test_failed_signing_leaves_nothing(self):
        """codesign упал: недособранное приложение не остаётся, остатки умерших сборок убираются (#154)."""
        import subprocess

        support = self.root / "support"
        support.mkdir()
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        (support / f".{native.APP}.{dead.pid}" / "Contents").mkdir(parents=True)  # умер посреди сборки

        def failing(cmd, *args, **kwargs):
            raise subprocess.CalledProcessError(1, cmd)

        with mock.patch.object(native.subprocess, "run", side_effect=failing), \
                mock.patch("sys.stderr"):
            self.assertIsNone(native.app())
        self.assertEqual([p.name for p in support.iterdir() if p.name.startswith(f".{native.APP}")], [])

    def test_bundle(self):
        exe = native.app()
        bundle = self.root / "support" / "Бормотограф.app"
        self.assertEqual(exe, bundle / "Contents" / "MacOS" / "bormotograf")
        self.assertEqual(exe.read_bytes(), b"helper v1")
        info = self.plistlib.loads((bundle / "Contents" / "Info.plist").read_bytes())
        self.assertEqual(info["CFBundleIdentifier"], "io.github.mbutov.bormotograf")
        self.assertEqual(info["CFBundleExecutable"], "bormotograf")
        self.assertTrue(info["LSUIElement"])
        self.assertIn("NSMicrophoneUsageDescription", info)
        self.assertIn("NSAudioCaptureUsageDescription", info)
        self.assertTrue((bundle / "Contents" / "Resources" / f"{info['CFBundleIconFile']}.icns").is_file())
        self.assertEqual(len(self.signed), 1)  # подписано до того, как встало на место
        self.assertEqual(sorted(p.name for p in (self.root / "support").iterdir()),
                         [".lock", "Бормотограф.app", "Бормотограф.app.sha256"])

    def test_rebuilt_only_after_helper_changed(self):
        native.app()
        native.app.cache_clear()
        native.app()
        self.assertEqual(len(self.signed), 1)
        self.helper.write_bytes(b"helper v2")  # обновление bormo
        native.app.cache_clear()
        exe = native.app()
        self.assertEqual(len(self.signed), 2)
        self.assertEqual(exe.read_bytes(), b"helper v2")

    def test_hosted(self):
        exe = native.app()
        self.assertEqual(native.hosted(["ffmpeg", "-i", "x"]), [str(exe), "host", "--", "ffmpeg", "-i", "x"])

    def test_not_macos_or_no_helper(self):
        with mock.patch.object(native.sys, "platform", "linux"):
            native.app.cache_clear()
            self.assertIsNone(native.app())
            self.assertEqual(native.hosted(["ffmpeg"]), ["ffmpeg"])
        native.path.return_value = None
        native.app.cache_clear()
        self.assertIsNone(native.app())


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


class AppDeviceTest(unittest.TestCase):
    """macOS не под приложением (команда без фонового процесса, запасной захват record): устройство пишет
    процесс захвата от имени Бормотограф.app, разрешение на микрофон - у него (#111)."""

    def setUp(self):
        self.mic = mock.Mock(id=73, isloopback=False)
        self.mic.name = "HECATE"
        for patcher in (mock.patch.object(native.sys, "platform", "darwin"),
                        mock.patch.dict(os.environ, {}, clear=False),
                        mock.patch.object(native, "app", return_value=Path("/x/Бормотограф.app/Contents/MacOS/bn"))):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("BORMO_NATIVE_APP", None)

    def test_wrapped_outside_app(self):
        device = native.app_device(self.mic)
        self.assertIsInstance(device, native.AppDevice)
        self.assertEqual((device.name, device.id, device.isloopback), ("HECATE", 73, False))
        with mock.patch.object(native, "supports", return_value=False):  # прежний помощник - процесс Python
            recorder = device.recorder(samplerate=16000, channels=1, blocksize=512)
        self.assertIsInstance(recorder, native.StreamRecorder)
        self.assertEqual(recorder.cmd, [str(native.app.return_value), "host", "--", sys.executable, "-m",
                                        "bormotograf.service.capture", "stream", "73", "16000"])
        self.mic.recorder.assert_not_called()

    def test_helper_mic(self):
        """Помощник умеет mic (#115): микрофон пишет он сам, от имени приложения."""
        with mock.patch.object(native, "supports", side_effect=lambda f: f == "mic"), \
                mock.patch.object(native, "path", return_value=Path("/env/bormotograf_native/bormotograf")):
            recorder = native.app_device(self.mic).recorder(samplerate=16000, channels=1, blocksize=512)
        self.assertEqual(recorder.cmd, [str(native.app.return_value), "host", "--", str(Path("/env/bormotograf_native/bormotograf")),
                                        "mic", "--device", "73", "--rate", "16000"])

    def test_as_is_in_app_or_elsewhere(self):
        os.environ["BORMO_NATIVE_APP"] = "/x/Бормотограф.app/Contents/MacOS/bn"
        self.assertIs(native.app_device(self.mic), self.mic)
        self.assertEqual(native.hosted(["ffmpeg"]), ["ffmpeg"])  # уже под приложением - без второго host
        del os.environ["BORMO_NATIVE_APP"]
        with mock.patch.object(native.sys, "platform", "linux"):
            self.assertIs(native.app_device(self.mic), self.mic)

    def test_no_app_records_itself(self):
        native.app.return_value = None
        native.app_device(self.mic).recorder(samplerate=16000, channels=1, blocksize=512)
        self.mic.recorder.assert_called_once()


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
