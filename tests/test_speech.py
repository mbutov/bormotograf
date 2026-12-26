"""Подготовка текста к синтезу: python -m unittest discover -s tests"""
import unittest

import golden

from bormotograf.voice.speech import speakable, stress_as_plus, without_stress

CASES = {case["text"]: case["spoken"] for case in golden.cases("say-dry-run")}
ENGLISH_WORDS = {case["text"]: case["spoken"] for case in golden.cases("english-words")}


class SpeakableTest(unittest.TestCase):
    def test_english_words(self):
        for word, expected in ENGLISH_WORDS.items():
            with self.subTest(word=word):
                self.assertEqual(speakable(word), expected)

    def test_cases(self):
        for source, expected in CASES.items():
            with self.subTest(source=source):
                self.assertEqual(speakable(source), expected)

    def test_long_numbers_read_by_digits(self):
        """От 34 цифр num2words не знает названий разрядов: число читается по цифрам, а не роняет say."""
        self.assertEqual(speakable("Код " + "12" * 17 + "."), "Код " + " ".join(["один", "два"] * 17) + ".")
        for text in ("7" * 400, "до " + "9" * 40 + " руб.", "1" * 40 + ".5 кг", "9" * 36 + "-й", "-" + "3" * 35):
            with self.subTest(text=text[:20]):
                self.assertNotRegex(speakable(text), r"\d")


    def test_failed_fragment_does_not_cancel_phrase(self):
        """Ошибка разбора одного фрагмента: он остаётся как есть, остальное читается (#74)."""
        import io
        from contextlib import redirect_stderr
        from unittest import mock

        from bormotograf.voice import speech

        real = speech.cardinal

        def broken(value, *args, **kwargs):
            if value == 7:
                raise ValueError("сбой разбора")
            return real(value, *args, **kwargs)

        err = io.StringIO()
        with mock.patch.object(speech, "cardinal", broken), redirect_stderr(err):
            text = speakable("Встреча 4 декабря в 10:00, задач 7, скидка 15%.")
        self.assertIn("четвёртого декабря", text)
        self.assertIn("десять часов", text)
        self.assertIn("пятнадцать процентов", text)
        self.assertIn("7", text)
        self.assertIn("сбой разбора", err.getvalue())

    def test_preposition_table_with_units(self):
        """Каждый предлог таблицы: число 1, 2, 5, 21 с единицей мужского и женского рода в нужном падеже."""
        from bormotograf.voice.speech import PREPOSITION_CASE

        forms = {  # падеж: (рубли для 1, 2, 5, 21), (минуты для 1, 2, 5, 21)
            "genitive": (("одного рубля", "двух рублей", "пяти рублей", "двадцати одного рубля"),
                         ("одной минуты", "двух минут", "пяти минут", "двадцати одной минуты")),
            "dative": (("одному рублю", "двум рублям", "пяти рублям", "двадцати одному рублю"),
                       ("одной минуте", "двум минутам", "пяти минутам", "двадцати одной минуте")),
            "prepositional": (("одном рубле", "двух рублях", "пяти рублях", "двадцати одном рубле"),
                              ("одной минуте", "двух минутах", "пяти минутах", "двадцати одной минуте")),
            "accusative": (("один рубль", "два рубля", "пять рублей", "двадцать один рубль"),
                           ("одну минуту", "две минуты", "пять минут", "двадцать одну минуту")),
        }
        for preposition, case in PREPOSITION_CASE.items():
            for unit, expected in zip(("руб.", "мин."), forms[case], strict=True):
                for number, form in zip((1, 2, 5, 21), expected, strict=True):
                    with self.subTest(preposition=preposition, number=number, unit=unit):
                        self.assertEqual(speakable(f"{preposition} {number} {unit}").rstrip("."),
                                         f"{preposition} {form}")


ACUTE = "\u0301"


class StressMarksTest(unittest.TestCase):
    """Знаки ударения для движков (#242): плюс перед гласной и ударение над гласной."""

    def test_acute_becomes_plus(self):
        self.assertEqual(stress_as_plus(f"за{ACUTE}мок и второ{ACUTE}й"), "з+амок и втор+ой")
        self.assertEqual(stress_as_plus(f"ЗА{ACUTE}МОК"), "З+АМОК")

    def test_plus_kept_once(self):
        self.assertEqual(stress_as_plus(f"з+а{ACUTE}мок и зам+ок"), "з+амок и зам+ок")

    def test_marks_removed(self):
        self.assertEqual(without_stress(f"з+амок, за{ACUTE}мок, +эхо и З+АМОК"), "замок, замок, эхо и ЗАМОК")
        self.assertEqual(without_stress(f"з+а{ACUTE}мок"), "замок")

    def test_other_pluses_kept(self):
        for text in ("2+2", "a + b", "C++", "си++", "+7 999", "a+б", "x+y"):
            with self.subTest(text=text):
                self.assertEqual(without_stress(text), text)
                self.assertEqual(stress_as_plus(text), text)


if __name__ == "__main__":
    unittest.main()
