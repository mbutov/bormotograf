"""Ударения для Silero (#240): RUAccent. python -m unittest discover -s tests"""
import importlib.util
import sys
import unittest
from unittest import mock

from bormotograf.voice import silero, stress


class FakeRuaccent:
    """process_all RUAccent: плюс перед первой гласной слова без плюса."""

    def process_all(self, text):
        return " ".join(w if "+" in w else w.replace("а", "+а", 1) for w in text.split(" "))


class AccentorTest(unittest.TestCase):
    def test_without_package_text_unchanged(self):
        with mock.patch.dict(sys.modules, {"ruaccent": None}):
            accentor = stress.Accentor()
        self.assertFalse(accentor.ready)
        self.assertEqual(accentor("замок"), "замок")

    def test_without_model_text_unchanged(self):
        with mock.patch.object(stress, "model_dir", return_value=None), \
                mock.patch.dict(sys.modules, {"ruaccent": mock.MagicMock()}):
            accentor = stress.Accentor()
        self.assertFalse(accentor.ready)
        self.assertEqual(accentor("замок"), "замок")

    def test_marks_text_for_silero(self):
        with mock.patch.object(stress, "_load", return_value=FakeRuaccent()):
            accentor = stress.Accentor()
        self.assertTrue(accentor.ready)
        self.assertEqual(silero.spoken("замок и втор+ой", accentor), "з+амок и втор+ой")
        self.assertEqual(silero.spoken("за\u0301мок", accentor), "з+амок")

    @unittest.skipUnless(importlib.util.find_spec("ruaccent"), "нет пакета ruaccent (bormotograf[silero])")
    def test_ruaccent_homographs(self):
        """Настоящий RUAccent с моделью из кэша: омографы по смыслу фразы."""
        if stress.model_dir() is None:
            self.skipTest("модель ударений не скачана: bormo setup --silero")
        accentor = stress.Accentor()
        self.assertIn("з+амок", accentor("Старинный замок на холме."))
        self.assertIn("зам+ок", accentor("Дверной замок сломался."))
        self.assertIn("втор+ой", accentor("Это второй вариант."))
        self.assertIn("зам+ок", accentor("Это з+амок, нет, зам+ок."))
        self.assertIn("Хл+опок - +это ткань", accentor("Хлопок - это ткань, а громкий хлопок напугал кота."))


if __name__ == "__main__":
    unittest.main()
