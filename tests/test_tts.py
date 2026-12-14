"""Выбор движка и голоса для say."""

import unittest
from unittest import mock

from bormotograf import models, tts
from bormotograf.tts import SILERO_VOICES, resolve


class ResolveTest(unittest.TestCase):
    def test_engine_by_voice(self):
        """Без --engine движок - по голосу: голоса Silero и Piper не пересекаются."""
        self.assertFalse(set(SILERO_VOICES) & set(models.VOICES))
        self.assertEqual(resolve(None, "xenia"), ("silero", "xenia"))
        self.assertEqual(resolve(None, "denis"), ("piper", "denis"))
        self.assertEqual(resolve(None, None), ("piper", None))
        self.assertEqual(resolve("silero", None), ("silero", None))
        self.assertEqual(resolve("silero", "baya"), ("silero", "baya"))

    def test_voice_of_other_engine(self):
        """Голос другого движка - ошибка с подсказкой, а не молча голос по умолчанию."""
        with self.assertRaises(SystemExit) as e:
            resolve("piper", "xenia")
        self.assertIn("--engine silero", str(e.exception.code))
        with self.assertRaises(SystemExit) as e:
            resolve("silero", "dmitri")
        self.assertIn("--engine piper", str(e.exception.code))

    def test_unknown_voice_lists_both_engines(self):
        with self.assertRaises(SystemExit) as e:
            resolve(None, "alice")
        self.assertIn("dmitri", str(e.exception.code))
        self.assertIn("xenia", str(e.exception.code))


class ModelKeyTest(unittest.TestCase):
    def test_one_model_per_voice(self):
        """Ключ модели в фоновом процессе - без скорости, голос по умолчанию назван явно (#73)."""
        self.assertEqual(tts.voice_key("piper", None), tts.voice_key("piper", models.DEFAULT_VOICE))
        self.assertEqual(tts.voice_key("silero", None), ("silero", "xenia"))
        self.assertEqual(tts.voice_key("silero", "baya"), ("silero", "baya"))

    def test_piper_speed_per_call(self):
        piper = tts.Piper.__new__(tts.Piper)  # без загрузки голоса
        piper._tts, piper.rate = mock.Mock(), 22050
        piper._tts.generate.return_value.samples = [0.0] * 10
        piper("раз", 1.3)
        piper("два")
        self.assertEqual([c.kwargs["speed"] for c in piper._tts.generate.call_args_list], [1.3, 1.0])


class ChunksTest(unittest.TestCase):
    def test_sentences_joined_up_to_limit(self):
        self.assertEqual(tts.chunks("Раз. Два! Три?", limit=9), ["Раз. Два!", "Три?"])
        self.assertEqual(tts.chunks("  "), [])

    def test_long_sentence_split(self):
        """Перечисление длиннее предела - кусками по запятым, а не одним куском (#163)."""
        text = ", ".join(f"пункт {i}" for i in range(400)) + "."
        parts = tts.chunks(text)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(p) <= 600 for p in parts), [len(p) for p in parts])
        self.assertEqual(" ".join(parts), text)
        words = " ".join(["слово"] * 300)  # без запятых - по словам
        self.assertTrue(all(len(p) <= 600 for p in tts.chunks(words)))



if __name__ == "__main__":
    unittest.main()
