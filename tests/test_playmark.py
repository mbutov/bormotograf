"""Отметка "сейчас играет" не глушит фразы навсегда, если процесс упал посреди фразы."""

import os
import tempfile
import time
import unittest
from unittest import mock

from bormotograf import talk


class PlayMarkTest(unittest.TestCase):
    def test_stale_mark_expires(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"BORMO_MODELS": tmp}):
            now = time.time()
            (talk._state() / "now.1").write_text(f"{now - 100} {now - 90}")  # упал час назад
            (talk._state() / "now.2").write_text(f"{now - 200}")  # старый вид, без конца
            (talk._state() / "now.3").write_text(f"{now - 1} {now + 10}")  # играет сейчас
            self.assertFalse(talk._is_echo(now - 300, now - 250))
            self.assertTrue(talk._is_echo(now, now + 2))
            self.assertEqual(sorted(p.name for p in talk._state().glob("now.*")), ["now.3"])  # просроченные удалены

    def test_broken_log_line_skipped(self):
        """Недописанная строка журнала ответов (сбой посреди записи) не ломает проверку каждой фразы."""
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"BORMO_MODELS": tmp}):
            now = time.time()
            (talk._state() / "log").write_text(f"{now - 10} {now - 5}\n{now - 3}\ngarbage\n\n")
            self.assertTrue(talk._is_echo(now - 9, now - 6))
            self.assertFalse(talk._is_echo(now - 3, now - 1))


if __name__ == "__main__":
    unittest.main()
