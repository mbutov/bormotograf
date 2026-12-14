"""Расшифровка: куда пишется файл, ход работы."""

import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from bormotograf import stt, transcribe
from bormotograf.transcribe import Report, free_path


class Stream(io.StringIO):
    def __init__(self, tty):
        super().__init__()
        self.tty = tty

    def isatty(self):
        return self.tty


class FreePathTest(unittest.TestCase):
    def test_existing_transcript_not_overwritten(self):
        """transcribe --speakers: занятое имя расшифровки - следующее свободное (#42)."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "созвон.txt"
            self.assertEqual(free_path(path), path)
            path.write_text("")
            (Path(tmp) / "созвон-2.txt").write_text("")
            self.assertEqual(free_path(path), Path(tmp) / "созвон-3.txt")


class ReportTest(unittest.TestCase):
    def report(self, tty):
        stream = Stream(tty)
        report = Report(stream)
        report.INTERVAL_S = 0  # каждое обновление - на экран
        return stream, report

    def test_terminal_updates_in_place(self):
        """В терминале доля разобранного - на месте, стирается перед следующим этапом."""
        stream, report = self.report(True)
        report.stage("распознавание: 00:10:00 записи")
        report.part(60, 600)
        report.part(300, 600)
        report.stage("подавление эха")
        line = "#   00:05:00 из 00:10:00 (50%)"
        self.assertEqual(stream.getvalue(), "# распознавание: 00:10:00 записи\n"
                                            "\r#   00:01:00 из 00:10:00 (10%)"
                                            f"\r{line}"
                                            "\r" + " " * len(line) + "\r"
                                            "# подавление эха\n")

    def test_not_terminal_only_stages(self):
        """Агенту и в файл - только этапы, без строк с \\r."""
        stream, report = self.report(False)
        report.stage("распознавание: 00:10:00 записи")
        report.part(300, 600)
        report.clear()
        self.assertEqual(stream.getvalue(), "# распознавание: 00:10:00 записи\n")

    def test_phrases_report_progress(self):
        stream, report = self.report(True)
        samples = np.zeros(120 * stt.RATE, dtype=np.float32)
        segments = [(0.0, np.zeros(stt.RATE, dtype=np.float32)), (60.0, np.zeros(stt.RATE, dtype=np.float32))]
        with mock.patch.object(stt, "split", return_value=segments):
            found = transcribe.phrases(samples, lambda segment: "слово", report, "распознавание микрофона")
        self.assertEqual(found, [(0.0, 1.0, "слово"), (60.0, 61.0, "слово")])
        output = stream.getvalue()
        self.assertTrue(output.startswith("# распознавание микрофона: 00:02:00 записи\n"))
        self.assertIn("00:01:00 из 00:02:00 (50%)", output)
        self.assertTrue(output.endswith("\r"))  # строка хода стёрта: дальше - расшифровка
        self.assertEqual(report.line, "")

    def test_quiet_by_default(self):
        """Фоновый процесс (короткие файлы) ничего не пишет."""
        with mock.patch.object(stt, "split", return_value=[]), mock.patch("sys.stderr", Stream(True)) as err:
            transcribe.phrases(np.zeros(stt.RATE, dtype=np.float32), lambda segment: "")
        self.assertEqual(err.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
