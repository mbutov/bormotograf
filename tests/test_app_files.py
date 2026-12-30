"""macOS (#111): файлы пользователя открывает команда, а не фоновый процесс под Бормотограф.app."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bormotograf.client import server
from bormotograf.voice import audiofile, transcribe


class TranscribeCopyTest(unittest.TestCase):
    """transcribe: короткий файл фоновому процессу - копией во временном каталоге, длинный - не ему."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.path = self.folder / "встреча.m4a"
        self.path.write_bytes(b"audio")
        self.asked = []

        def ask(**message):
            self.asked.append(message)
            self.assertEqual(Path(message["path"]).read_bytes(), b"audio")  # копия на месте, пока идёт запрос
            return [(0.0, "я", "привет")]

        for patcher in (mock.patch.object(transcribe.sys, "platform", "darwin"),
                        mock.patch.object(server, "ask", side_effect=ask)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_copy_sent(self):
        with mock.patch.object(audiofile, "duration", return_value=12.0):
            self.assertEqual(transcribe.in_server(self.path, "я", "собеседник"), [(0.0, "я", "привет")])
        sent = Path(self.asked[0]["path"])
        self.assertNotEqual(sent.parent, self.folder)
        self.assertEqual(sent.suffix, ".m4a")
        self.assertFalse(sent.exists())  # временный каталог убран

    def test_error_names_users_file(self):
        """Ошибка фонового процесса называет файл пользователя, а не временную копию (#232)."""
        def fail(**message):
            raise SystemExit(f"в файле {message['path']} нет звуковой дорожки")

        with mock.patch.object(audiofile, "duration", return_value=12.0), \
                mock.patch.object(server, "ask", side_effect=fail):
            with self.assertRaises(SystemExit) as raised:
                transcribe.in_server(self.path, "я", "собеседник")
        self.assertEqual(str(raised.exception), f"в файле {self.path} нет звуковой дорожки")

    def test_long_or_unknown_done_here(self):
        for seconds in (None, server.MAX_FILE_S + 1):
            with mock.patch.object(audiofile, "duration", return_value=seconds):
                self.assertIsNone(transcribe.in_server(self.path, "я", "собеседник"))
        self.assertEqual(self.asked, [])
