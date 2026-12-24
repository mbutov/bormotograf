"""Отметки времени расшифровки файла: всегда ЧЧ:ММ:СС."""

import unittest

from bormotograf.voice.transcribe import stamp


class StampTest(unittest.TestCase):
    def test_always_hours_minutes_seconds(self):
        self.assertEqual(stamp(0), "00:00:00")
        self.assertEqual(stamp(195.7), "00:03:15")
        self.assertEqual(stamp(3903), "01:05:03")
        self.assertEqual(stamp(36000), "10:00:00")



class NoAudioTest(unittest.TestCase):
    def test_file_without_audio_track(self):
        """Запись экрана без звука - сообщение, а не IndexError из декодера."""
        from unittest import mock

        from bormotograf.voice import audiofile, transcribe

        with mock.patch.object(audiofile, "track_titles", return_value=[]):
            with self.assertRaises(SystemExit) as caught:
                transcribe.labeled_phrases("экран.mp4", recognize=None)
        self.assertIn("нет звуковой дорожки", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
