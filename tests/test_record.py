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
