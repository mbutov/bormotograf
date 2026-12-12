"""macOS (#111): файлы пользователя открывает команда, а не фоновый процесс под Бормотограф.app."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bormotograf import server, transcribe


class OutputFileTest(unittest.TestCase):
    """say -o: фоновый процесс пишет во временный каталог, на место файл переносит команда."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.target = str(self.folder / "ответ.ogg")
        patcher = mock.patch.object(server.sys, "platform", "darwin")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_moved_into_place(self):
        with server.OutputFile(self.target) as written:
            self.assertNotEqual(written.path, self.target)
            self.assertTrue(written.path.endswith(".ogg"))
            Path(written.path).write_bytes(b"opus")
        self.assertEqual(Path(self.target).read_bytes(), b"opus")
        self.assertFalse(os.path.exists(written.folder))

    def test_cancelled_or_failed_not_moved(self):
        with server.OutputFile(self.target) as written:
            written.cancel()  # фонового процесса нет: пишет сама команда, прямо в target
            self.assertEqual(written.path, self.target)
        with self.assertRaises(SystemExit), server.OutputFile(self.target) as written:
            Path(written.path).write_bytes(b"half")
            raise SystemExit("ошибка фонового процесса")
        self.assertFalse(Path(self.target).exists())
        self.assertFalse(os.path.exists(written.folder))

    def test_as_is_elsewhere(self):
        with mock.patch.object(server.sys, "platform", "linux"), server.OutputFile(self.target) as written:
            self.assertEqual(written.path, self.target)
        with server.OutputFile(None) as written:
            self.assertIsNone(written.path)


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
        with mock.patch.object(transcribe, "duration", return_value=12.0):
            self.assertEqual(transcribe.in_server(self.path, "я", "собеседник"), [(0.0, "я", "привет")])
        sent = Path(self.asked[0]["path"])
        self.assertNotEqual(sent.parent, self.folder)
        self.assertEqual(sent.suffix, ".m4a")
        self.assertFalse(sent.exists())  # временный каталог убран

    def test_long_or_unknown_done_here(self):
        for seconds in (None, server.MAX_FILE_S + 1):
            with mock.patch.object(transcribe, "duration", return_value=seconds):
                self.assertIsNone(transcribe.in_server(self.path, "я", "собеседник"))
        self.assertEqual(self.asked, [])
