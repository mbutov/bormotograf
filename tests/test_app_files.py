"""macOS (#111): файлы пользователя открывает команда, а не фоновый процесс под Бормотограф.app."""

import errno
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bormotograf.client import server
from bormotograf.voice import audiofile, transcribe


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

    def test_move_failed_keeps_file(self):
        """Перенос не удался: готовый файл остаётся, сообщение - где он и почему, без трассировки."""
        target = str(self.folder / "нет" / "ответ.ogg")
        with self.assertRaises(SystemExit) as caught, server.OutputFile(target) as written:
            Path(written.path).write_bytes(b"opus")
        message = str(caught.exception)
        self.assertIn(target, message)
        self.assertIn(written.path, message)
        self.assertNotIn("\n", message)
        self.assertEqual(Path(written.path).read_bytes(), b"opus")
        self.addCleanup(shutil.rmtree, written.folder, True)
        full = OSError(errno.ENOSPC, "No space left on device")
        with self.assertRaises(SystemExit) as caught, mock.patch.object(shutil, "move", side_effect=full), \
                server.OutputFile(self.target) as written:
            Path(written.path).write_bytes(b"opus")
        self.assertIn("No space left on device", str(caught.exception))
        self.assertTrue(Path(written.path).exists())
        self.addCleanup(shutil.rmtree, written.folder, True)

    def test_as_is_elsewhere(self):
        with mock.patch.object(server.sys, "platform", "linux"), server.OutputFile(self.target) as written:
            self.assertEqual(written.path, self.target)
        with server.OutputFile(None) as written:
            self.assertIsNone(written.path)


class CheckTargetTest(unittest.TestCase):
    """say -o: каталог проверяется до синтеза, одинаково в Linux и macOS."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)

    def test_folder_must_exist_and_be_writable(self):
        server.check_target(os.path.join(self.folder, "ответ.ogg"))
        missing = os.path.join(self.folder, "нет")
        with self.assertRaisesRegex(SystemExit, "нет каталога"):
            server.check_target(os.path.join(missing, "ответ.ogg"))
        with self.assertRaisesRegex(SystemExit, "нет прав"), mock.patch.object(server.os, "access", return_value=False):
            server.check_target(os.path.join(self.folder, "ответ.ogg"))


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
