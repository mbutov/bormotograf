"""Отсев шума распознавания: python -m unittest discover -s tests"""
import unittest

from bormotograf.stt import is_filler

NOISE = ["Mm-hmm.", "Okay.", "Ohh.", "Yep.", "The.", "Thank you.", "Let me show.", "Which is.", "Do you.",
         "Ohh, I'm not gon"]  # хвост эха после фразы пользователя (Windows, live)
SPEECH = ["Угу.", "Okay, давай", "4, 5, 6.", "DLS.", "S 4.", "ready for review", "Kafka.", "Spring Boot.",
          "It depends.", "Yura."]


class FillerTest(unittest.TestCase):
    def test_noise(self):
        for text in NOISE:
            with self.subTest(text=text):
                self.assertTrue(is_filler(text))

    def test_speech(self):
        for text in SPEECH:
            with self.subTest(text=text):
                self.assertFalse(is_filler(text))


if __name__ == "__main__":
    unittest.main()
