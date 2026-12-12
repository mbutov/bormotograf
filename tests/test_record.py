"""Остановка записи: сигнал одному процессу bormo record доходит и до ffmpeg."""

import signal
import subprocess
import sys
import threading
import time
import unittest

from bormotograf import record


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


if __name__ == "__main__":
    unittest.main()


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
