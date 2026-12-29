"""Остановка записи: сигнал одному процессу bormo record доходит и до ffmpeg."""

import os
import signal
import subprocess
import sys
import threading
import time
import unittest

from bormotograf.commands import record
from bormotograf.voice import audiofile


@unittest.skipIf(sys.platform == "win32", "в Windows запись останавливается через stdin ffmpeg")
class RecordStopTest(unittest.TestCase):
    def test_interrupt_of_bormo_alone_stops_ffmpeg(self):
        """kill -INT только процессу bormo record (не Ctrl+C всей группе): запись всё равно останавливается.

        Раньше считалось, что ffmpeg получил сигнал сам: запись шла дальше и не реагировала на --stop."""
        # "ffmpeg" в своей группе процессов: сигнал, посланный тесту, до него не доходит
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True,
                                stderr=subprocess.DEVNULL)
        previous = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, previous)
        self.addCleanup(proc.kill)
        threading.Timer(0.5, signal.raise_signal, [signal.SIGINT]).start()
        started = time.time()
        record.wait(proc, [])
        self.assertLess(time.time() - started, 10)
        self.assertIsNotNone(proc.poll())



class RecordStopRequestTest(unittest.TestCase):
    """bormo record --stop: честный ответ, идёт ли запись, и ожидание конца записи."""

    def setUp(self):
        import os
        import tempfile
        from unittest import mock

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        # "запись" в этих тестах - сам процесс тестов: он не bormo record
        patcher = mock.patch("bormotograf.system.procs.pid_is_bormo", return_value=True)
        self.is_bormo = patcher.start()
        self.addCleanup(patcher.stop)
        record.config_path().parent.mkdir(parents=True)

    def stop(self, **kw):
        import io
        from contextlib import redirect_stderr

        err = io.StringIO()
        with redirect_stderr(err):
            code = record.request_stop(**kw)
        return code, err.getvalue()

    def test_not_recording(self):
        record.stop_path().touch()  # просьба, оставшаяся от прошлого раза
        self.assertEqual(self.stop(), (1, "запись не идёт\n"))
        self.assertFalse(record.stop_path().exists())

    def test_dead_recording_mark_removed(self):
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        record.pid_path().write_text(f'{{"pid": {dead.pid}, "target": "x.mkv"}}', encoding="utf-8")
        self.assertEqual(self.stop()[0], 1)
        self.assertFalse(record.pid_path().exists())

    def test_waits_for_recording_to_finish(self):
        record.write_pid("встреча.mkv")

        def recorder():  # как wait(): видит просьбу, дописывает файл, убирает отметку
            while not record.stop_path().exists():
                time.sleep(0.05)
            time.sleep(0.3)
            record.clear_pid()

        threading.Thread(target=recorder, daemon=True).start()
        code, said = self.stop()
        self.assertEqual(code, 0)
        self.assertIn("запись остановлена: встреча.mkv", said)
        self.assertFalse(record.pid_path().exists())

    def test_still_finishing_reported(self):
        record.write_pid("встреча.mkv")
        code, said = self.stop(wait_s=0.3)
        self.assertEqual(code, 0)
        self.assertIn("ещё дописывается: встреча.mkv", said)
        record.clear_pid()
        self.assertFalse(record.pid_path().exists())

    def test_stale_mark_of_other_process_ignored(self):
        """Запись умерла без уборки, её номер достался чужому процессу: отметка не мешает (#140)."""
        record.write_pid("встреча.mkv")
        self.is_bormo.return_value = False
        self.assertIsNone(record.running())
        self.assertFalse(record.pid_path().exists())

    def test_second_recording_refused(self):
        """Вторая запись при идущей - отказ, отметка первой не затирается (#140)."""
        from unittest import mock

        record.write_pid("встреча.mkv")
        self.addCleanup(record.clear_pid)
        with mock.patch.object(record, "need_ffmpeg", side_effect=AssertionError("дошло до записи")), \
                self.assertRaises(SystemExit) as error:
            record.record()
        self.assertIn("запись уже идёт: встреча.mkv", str(error.exception))
        self.assertIn("встреча.mkv", record.pid_path().read_text(encoding="utf-8"))



class MacCommandTest(unittest.TestCase):
    """macOS (#106): экраны - avfoundation по одному, звук - от bormo по TCP, как в Windows."""

    SCREENS = (("0", 2880, 1800, 0, 0), ("1", 1920, 1080, 1440, 0))

    def run_command(self, settings, screens=SCREENS):
        from types import SimpleNamespace
        from unittest import mock

        mic, tap = SimpleNamespace(name="HECATE"), SimpleNamespace(name="звук выхода (process tap)")
        feeders = [SimpleNamespace(url=lambda: "tcp://127.0.0.1:1001"), SimpleNamespace(url=lambda: "tcp://127.0.0.1:1002")]
        with mock.patch.object(record, "MACOS", True), mock.patch.object(record, "WINDOWS", False), \
                mock.patch.object(record, "screens", return_value=list(screens)), \
                mock.patch.object(record, "input_queue", return_value=[]), \
                mock.patch.object(record, "audio_inputs", return_value=[("микрофон", mic, mic.name),
                                                                        ("собеседники", tap, tap.name)]):
            return record.command({**record.DEFAULTS, **settings}, "call.mkv", feeders)

    def test_each_screen_by_avfoundation(self):
        cmd, videos, _ = self.run_command({"video": "screens", "screens": ["0", "1"], "fps": 15})
        self.assertEqual([v[0] for v in videos], ["0", "1"])
        inputs = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "-i"]
        self.assertEqual(inputs, ["Capture screen 0:none", "Capture screen 1:none",
                                  "tcp://127.0.0.1:1001", "tcp://127.0.0.1:1002"])
        self.assertEqual(cmd.count("avfoundation"), 2)
        self.assertEqual(cmd[cmd.index("avfoundation") + 3:cmd.index("avfoundation") + 5], ["-pixel_format", "nv12"])
        self.assertNotIn("pulse", cmd)
        self.assertIn("amix=inputs=2:normalize=0", " ".join(cmd))

    def test_encoder_keeps_no_frames(self):
        """Кодировщик видео без очереди кадров: иначе при остановке терялся конец звука (#254)."""
        cmd, _, _ = self.run_command({"video": "desktop"})
        self.assertEqual(cmd[cmd.index("-tune") + 1], "zerolatency")

    def test_desktop_is_main_screen(self):
        """Весь рабочий стол avfoundation не склеивает: сохранённый "desktop" - основной экран."""
        cmd, videos, _ = self.run_command({"video": "desktop"})
        self.assertEqual(videos, [self.SCREENS[0]])
        self.assertIn("Capture screen 0:none", cmd)


@unittest.skipIf(sys.platform == "win32", "в Windows запись останавливается через stdin ffmpeg")
class StuckFfmpegTest(unittest.TestCase):
    def test_killed_when_ignoring_stop(self):
        """ffmpeg не отвечает на SIGINT (macOS ждёт разрешения на запись экрана): через STOP_KILL_S - снять."""
        from unittest import mock

        proc = subprocess.Popen([sys.executable, "-c", "import signal, time; signal.signal(signal.SIGINT, signal.SIG_IGN); time.sleep(30)"],
                                start_new_session=True)
        self.addCleanup(proc.kill)
        previous = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, previous)
        threading.Timer(0.3, signal.raise_signal, [signal.SIGTERM]).start()
        started = time.time()
        with mock.patch.object(record, "STOP_KILL_S", 1.0):
            record.wait(proc, [])
        self.assertLess(time.time() - started, 5)
        self.assertIsNotNone(proc.poll())


class RecordDirTest(unittest.TestCase):
    """Каталог для записей (#108): в macOS ~/Movies, при настройке введённый каталог должен быть."""

    def setUp(self):
        import tempfile
        from pathlib import Path
        from unittest import mock

        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.home)
        patcher = mock.patch.object(record.Path, "home", return_value=self.home)
        patcher.start()
        self.addCleanup(patcher.stop)

    def answer(self, *answers, current=None, macos=False):
        from unittest import mock

        printed = []
        with mock.patch.object(record, "MACOS", macos), \
                mock.patch("builtins.input", side_effect=answers), \
                mock.patch("builtins.print", side_effect=lambda *a, **k: printed.append(" ".join(map(str, a)))):
            return record.ask_dir(current), printed

    def test_macos_movies(self):
        from unittest import mock

        with mock.patch.object(record, "MACOS", True):
            self.assertEqual(record.videos_dir(), self.home / "Movies")

    def test_enter_takes_default_even_if_missing(self):
        folder, printed = self.answer("", macos=True)
        self.assertEqual(folder, str(self.home / "Movies"))
        self.assertEqual(printed, [])

    def test_missing_other_dir_asked_again(self):
        other = self.home / "calls"
        folder, printed = self.answer(str(self.home / "nope"), str(other), "", macos=True)
        self.assertEqual(folder, str(self.home / "Movies"))
        self.assertTrue(any("nope" in line for line in printed))
        other.mkdir()
        folder, _ = self.answer(str(other))
        self.assertEqual(folder, str(other))

    def test_saved_missing_dir_falls_back_to_default(self):
        folder, printed = self.answer("", "", current=str(self.home / "gone"), macos=True)
        self.assertEqual(folder, str(self.home / "Movies"))
        self.assertEqual(len(printed), 1)

    def test_relative_saved_absolute(self):
        import os

        (self.home / "rec").mkdir()
        cwd = os.getcwd()
        os.chdir(self.home)
        self.addCleanup(os.chdir, cwd)
        folder, _ = self.answer("rec")
        self.assertTrue(record.Path(folder).is_absolute())
        self.assertEqual(record.Path(folder).resolve(), (self.home / "rec").resolve())  # macOS: /var - ссылка


class WaylandCommandTest(unittest.TestCase):
    def test_portal_screens_from_channels(self):
        """Wayland: экраны - каналы y4m от GStreamer со временем по часам, нечётный размер - обрезка."""
        from unittest import mock

        settings = {**record.DEFAULTS, "mic": None, "speaker": None, "video": "wayland"}
        screens_in = [("экран 1", 1920, 1080, 0, 0, "/tmp/x/screen0.y4m"),
                      ("экран 2", 1025, 769, 1920, 0, "/tmp/x/screen1.y4m")]
        with mock.patch.object(record, "input_queue", return_value=[]):
            cmd, videos, sounds = record.command(settings, "out.mkv", screens_in=screens_in)
        self.assertEqual(videos, [s[:5] for s in screens_in])
        self.assertEqual(sounds, [])
        self.assertEqual(cmd.count("yuv4mpegpipe"), 2)
        self.assertEqual(cmd.count("-use_wallclock_as_timestamps"), 2)
        self.assertNotIn("x11grab", cmd)
        graph = cmd[cmd.index("-filter_complex") + 1]
        self.assertEqual(graph, "[1:v]crop=1024:768:0:0[v1]")
        maps = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "-map"]
        self.assertEqual(maps, ["0:v", "[v1]"])

    def test_crop_and_mix_share_one_graph(self):
        """Обрезка экрана и общая дорожка - в одном -filter_complex: второй ffmpeg не принял бы."""
        from unittest import mock

        settings = {**record.DEFAULTS, "video": "wayland"}
        sounds = [(audiofile.MIC_TRACK, None, "mic"), (audiofile.THEM_TRACK, None, "out")]
        feeders = [mock.Mock(url=lambda: "tcp://127.0.0.1:1"), mock.Mock(url=lambda: "tcp://127.0.0.1:2")]
        with mock.patch.object(record, "input_queue", return_value=[]), \
                mock.patch.object(record, "audio_inputs", return_value=sounds):
            cmd, _, _ = record.command(settings, "out.mkv", feeders, [("экран", 1025, 768, 0, 0, "/tmp/x/s.y4m")])
        self.assertEqual(cmd.count("-filter_complex"), 1)
        self.assertEqual(cmd[cmd.index("-filter_complex") + 1],
                         "[0:v]crop=1024:768:0:0[v0];[1:a][2:a]amix=inputs=2:normalize=0[all]")

    def test_x11_settings_refused_in_wayland(self):
        from unittest import mock

        settings = {**record.DEFAULTS, "video": "desktop"}
        with mock.patch.object(record, "WINDOWS", False), mock.patch.object(record, "MACOS", False), \
                mock.patch.object(record.wayland, "session", return_value=True), \
                mock.patch.object(record.wayland, "problem", return_value=None), \
                self.assertRaises(SystemExit) as e:
            record.video_inputs(settings)
        self.assertIn("--setup", str(e.exception))


@unittest.skipUnless(hasattr(os, "mkfifo"), "Wayland и каналы mkfifo - только Linux")
class WaylandOpenFailureTest(unittest.TestCase):
    """Портал не открылся до конца (отмена, Ctrl+C в окне выбора, mkfifo): сеанс закрыт, каналы убраны."""

    def setUp(self):
        from unittest import mock

        self.portals = []
        self.failure = None
        test = self

        class FakePortal:
            def __init__(self):
                self.closed = False
                self.streams, self.token, self.fd = [(7, 1920, 1080, 0, 0)], None, None
                test.portals.append(self)

            def open(self, token=None):
                if test.failure:
                    raise test.failure
                return self

            def close(self):
                self.closed = True

        self.folders = []

        def mkdtemp(**kwargs):
            self.folders.append(real_mkdtemp(**kwargs))
            return self.folders[-1]

        import tempfile

        real_mkdtemp = tempfile.mkdtemp
        for patcher in (mock.patch.object(record.wayland, "session", return_value=True),
                        mock.patch.object(record.wayland, "problem", return_value=None),
                        mock.patch.object(record.wayland, "Portal", FakePortal),
                        mock.patch.object(record.tempfile, "mkdtemp", mkdtemp),
                        mock.patch.object(record.sys, "stderr")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def open(self):
        return record.open_screens({**record.DEFAULTS, "video": "wayland", "portal_token": "ключ"}, False)

    def test_open_failed_or_interrupted(self):
        for failure, expected in ((record.wayland.PortalError("выбор экранов отменён"), SystemExit),
                                  (KeyboardInterrupt(), KeyboardInterrupt), (TimeoutError(), TimeoutError)):
            self.failure = failure
            with self.assertRaises(expected):
                self.open()
            self.assertTrue(self.portals[-1].closed, failure)
        self.assertEqual(self.folders, [])

    def test_channel_failed(self):
        from unittest import mock

        with mock.patch.object(record.wayland, "fifo", side_effect=OSError("mkfifo")), self.assertRaises(OSError):
            self.open()
        self.assertTrue(self.portals[-1].closed)
        self.assertFalse(record.Path(self.folders[-1]).exists())

    def test_opened_kept_open(self):
        portal, screens_in, channels = self.open()
        self.addCleanup(record.close_screens, portal, [], channels)
        self.assertFalse(portal.closed)
        self.assertEqual(len(screens_in), 1)
        self.assertTrue(record.Path(channels).is_dir())


if __name__ == "__main__":
    unittest.main()
