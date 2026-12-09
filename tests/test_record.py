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


if __name__ == "__main__":
    unittest.main()
