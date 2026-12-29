"""Звук записи получает только ffmpeg этого пользователя."""

import shutil
import socket
import stat
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

from bormotograf.system import ffinput

WINDOWS = sys.platform == "win32"
SOUND = b"\x00\x00\x00\x3f" * 16000
FFMPEG = shutil.which("ffmpeg")
WAIT_S = 20


class ListenerTest(unittest.TestCase):
    def setUp(self):
        self.listener = ffinput.Listener()
        self.addCleanup(self.listener.close)

    def feed(self):
        """Отдать SOUND первому допущенному подключению."""
        def run():
            with self.listener.accept() as conn:
                conn.sendall(SOUND)
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return thread

    def connect(self):
        if WINDOWS:
            return socket.create_connection(("127.0.0.1", self.listener.port), timeout=WAIT_S)
        conn = socket.socket(socket.AF_UNIX)
        conn.settimeout(WAIT_S)
        conn.connect(self.listener.url.removeprefix("unix://"))
        return conn

    @unittest.skipUnless(FFMPEG, "нет ffmpeg")
    def test_ffmpeg_reads_sound(self):
        thread = self.feed()
        done = subprocess.run([FFMPEG, "-v", "error", "-f", "f32le", "-ar", "16000", "-ac", "1",
                               "-i", self.listener.url, "-f", "f32le", "-"], stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=WAIT_S, check=False)
        thread.join(WAIT_S)
        self.assertEqual(done.stdout, SOUND, done.stderr)

    @unittest.skipIf(WINDOWS, "в Windows - порт с проверкой процесса")
    def test_socket_closed_to_others(self):
        folder = Path(self.listener.url.removeprefix("unix://")).parent
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        self.listener.close()
        self.assertFalse(folder.exists())

    @unittest.skipUnless(WINDOWS, "проверка процесса - только в Windows")
    def test_foreign_process_refused_and_waiting_goes_on(self):
        with mock.patch.object(ffinput, "is_own", side_effect=[False, True]):
            self.feed()
            with self.connect() as foreign:
                self.assertEqual(foreign.recv(1), b"")
            with self.connect() as own:
                self.assertTrue(own.recv(1024))

    @unittest.skipUnless(WINDOWS, "проверка процесса - только в Windows")
    def test_system_process_is_not_own(self):
        self.assertIsNotNone(ffinput._user_sid(ffinput.os.getpid()))
        self.assertIsNone(ffinput._user_sid(4))  # System


if __name__ == "__main__":
    unittest.main()
