"""Выбор движка и голоса для say."""

import unittest

from bormotograf import models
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


if __name__ == "__main__":
    unittest.main()
