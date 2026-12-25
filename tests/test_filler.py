"""Отсев шума распознавания: python -m unittest discover -s tests"""
import types
import unittest

import numpy as np

from bormotograf.voice import stt
from bormotograf.voice.stt import is_filler, is_noise

NOISE = ["Mm-hmm.", "Okay.", "Ohh.", "Yep.", "The.", "Thank you.", "Let me show.", "Which is.", "Do you.",
         "Ohh, I'm not gon"]  # хвост эха после фразы пользователя (Windows, live)
SPEECH = ["Угу.", "Okay, давай", "4, 5, 6.", "DLS.", "S 4.", "ready for review", "Kafka.", "Spring Boot.",
          "It depends.", "Yura."]
REPLIES = ["Yes.", "No.", "Thank you.", "Okay.", "What do you mean?", "Sorry, I need to go."]
CLEAR = (20, -0.2)  # окна речи Silero, средний логарифм вероятности: чётко сказанная фраза


class FillerTest(unittest.TestCase):
    def test_noise(self):
        for text in NOISE:
            with self.subTest(text=text):
                self.assertTrue(is_filler(text))

    def test_speech(self):
        for text in SPEECH:
            with self.subTest(text=text):
                self.assertFalse(is_filler(text))


class NoiseTest(unittest.TestCase):
    def test_clear_english_reply_kept(self):
        for text in REPLIES:
            with self.subTest(text=text):
                self.assertFalse(is_noise(text, *CLEAR))

    def test_unclear_english_reply_dropped(self):
        for text in REPLIES:
            for windows, log_prob in ((stt.CLEAR_WINDOWS - 1, -0.2), (20, stt.CLEAR_LOG_PROB - 0.05), (0, -0.3)):
                with self.subTest(text=text, windows=windows, log_prob=log_prob):
                    self.assertTrue(is_noise(text, windows, log_prob))

    def test_interjections_always_dropped(self):
        for text in ("Mm-hmm.", "Ohh.", "Uh-huh, mm.", "Hmm?"):
            with self.subTest(text=text):
                self.assertTrue(is_noise(text, *CLEAR))

    def test_speech_never_dropped(self):
        for text in SPEECH:
            with self.subTest(text=text):
                self.assertFalse(is_noise(text, 0, -2.0))


def recognizer(text, windows, log_probs):
    """Recognizer без моделей: заданный текст, уверенность токенов и окна речи Silero."""
    result = types.SimpleNamespace(text=text, ys_log_probs=log_probs)
    stream = types.SimpleNamespace(accept_waveform=lambda rate, audio: None, result=result)
    model = types.SimpleNamespace(create_stream=lambda: stream, decode_stream=lambda s: None)
    rec = stt.Recognizer.__new__(stt.Recognizer)
    rec._recognizer = model
    rec._speech_windows = lambda audio: windows
    return rec


class RecognizerTest(unittest.TestCase):
    audio = np.zeros(stt.RATE, dtype=np.float32)

    def test_clear_reply_kept(self):
        self.assertEqual(recognizer(" Yes. ", 15, [-0.1, -0.3])(self.audio), "Yes.")

    def test_short_reply_dropped(self):
        self.assertEqual(recognizer("Yes.", 6, [-0.1, -0.3])(self.audio), "")

    def test_unsure_reply_dropped(self):
        self.assertEqual(recognizer("Thank you.", 20, [-0.2, -1.0])(self.audio), "")

    def test_interjection_dropped(self):
        self.assertEqual(recognizer("Mm-hmm.", 30, [-0.05])(self.audio), "")

    def test_noise_without_speech_dropped(self):
        self.assertEqual(recognizer("Да.", 0, [-1.2])(self.audio), "")

    def test_unsure_short_phrase_dropped(self):
        """"Да." на шорохе или обрывке эха: окон речи немного, модель не уверена (#239)."""
        self.assertEqual(recognizer("Да.", 8, [-1.2, -1.1])(self.audio), "")

    def test_unsure_long_phrase_kept(self):
        self.assertEqual(recognizer("Да, давай так и сделаем.", 40, [-1.2])(self.audio), "Да, давай так и сделаем.")

    def test_quiet_short_reply_kept(self):
        self.assertEqual(recognizer("Да.", 0, [-0.66])(self.audio), "Да.")

    def test_russian_kept(self):
        self.assertEqual(recognizer("Да.", 15, [-0.3])(self.audio), "Да.")

    def test_empty(self):
        self.assertEqual(recognizer("", 0, [])(self.audio), "")


if __name__ == "__main__":
    unittest.main()
