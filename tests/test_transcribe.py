"""Расшифровка: куда пишется файл."""

import tempfile
import unittest
from pathlib import Path

from bormotograf.transcribe import free_path


class FreePathTest(unittest.TestCase):
    def test_existing_transcript_not_overwritten(self):
        """transcribe --speakers: занятое имя расшифровки - следующее свободное (#42)."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "созвон.txt"
            self.assertEqual(free_path(path), path)
            path.write_text("")
            (Path(tmp) / "созвон-2.txt").write_text("")
            self.assertEqual(free_path(path), Path(tmp) / "созвон-3.txt")


if __name__ == "__main__":
    unittest.main()
