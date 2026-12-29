"""Чтение текста помощником: python -m unittest discover -s tests

Сами правила чтения проверяют тесты помощника (native/bormotograf/src/text) и
test_blackbox (say --dry-run) на эталонах tests/golden.
"""
import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from bormotograf.system import native
from bormotograf.voice.speech import speakable
from bormotograf.voice.tts import engine_text

STRESSED = "Это втор+ой за\u0301мок, 2+2."


class SpeakableTest(unittest.TestCase):
    def test_text_in_words(self):
        self.assertEqual(speakable("Встреча 4 декабря, скидка 15%."),
                         "Встреча четвёртого декабря, скидка пятнадцать процентов.")

    def test_nothing_to_say(self):
        for text in ("", " \n", "\U0001F44D", "```\nx = 1\n```"):
            with self.subTest(text=text):
                self.assertEqual(speakable(text), "")

    def test_lone_surrogate_dropped(self):
        self.assertEqual(speakable("да\udcff нет"), "да нет")

    def test_stress_by_engine(self):
        self.assertEqual(speakable(STRESSED), "Это второй замок, два плюс два.")
        self.assertEqual(speakable(STRESSED, "silero"), "Это втор+ой з+амок, два плюс два.")

    def test_accentor_only_for_silero(self):
        self.assertEqual(engine_text("silero", "замок", str.upper), "ЗАМОК")
        self.assertEqual(engine_text("piper", "замок", str.upper), "замок")


class HelperFailureTest(unittest.TestCase):
    def read(self, text):
        """(прочитанное, stderr)"""
        err = io.StringIO()
        with redirect_stderr(err):
            return speakable(text), err.getvalue()

    def test_failure_does_not_cancel_phrase(self):
        """Помощник упал: фраза звучит как есть, причина - в stderr (#74)."""
        failed = subprocess.CompletedProcess([], 1, b"", "помощник: сбой разбора\n".encode())
        with mock.patch("subprocess.run", return_value=failed):
            text, err = self.read("задач 7")
        self.assertEqual(text, "задач 7")
        self.assertIn("сбой разбора", err)

    def test_broken_helper_does_not_cancel_phrase(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(native, "path", return_value=Path(tmp) / "нет"):
            text, err = self.read("задач 7")
        self.assertEqual(text, "задач 7")
        self.assertIn("прозвучит как есть", err)

    def test_no_helper(self):
        with mock.patch.object(native, "path", return_value=None), self.assertRaises(SystemExit) as stop:
            speakable("задач 7")
        self.assertIn("переустановите", str(stop.exception))


if __name__ == "__main__":
    unittest.main()
