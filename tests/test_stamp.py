"""Отметки времени расшифровки файла: всегда ЧЧ:ММ:СС."""

import unittest

from bormotograf.voice.transcribe import stamp


class StampTest(unittest.TestCase):
    def test_always_hours_minutes_seconds(self):
        self.assertEqual(stamp(0), "00:00:00")
        self.assertEqual(stamp(195.7), "00:03:15")
        self.assertEqual(stamp(3903), "01:05:03")
        self.assertEqual(stamp(36000), "10:00:00")


if __name__ == "__main__":
    unittest.main()
