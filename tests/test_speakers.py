"""Справочник голосов и имена говорящих: на подменных отпечатках, без модели."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import numpy as np

from bormotograf import models, speakers

A, B = np.eye(4, dtype=np.float32)[:2]


class SpeakersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {"BORMO_MODELS": self.tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)

    def label(self, key):
        phrases = [(0.0, 3.0, "первая"), (3.0, 6.0, "вторая"), (6.0, 9.0, "третья")]
        with mock.patch.object(speakers, "embeddings", return_value=np.array([A, B, A])):
            return speakers.label(phrases, np.zeros(1, dtype=np.float32), key)

    def name(self, path, *pairs):
        with redirect_stdout(io.StringIO()) as out:
            speakers.name(path, pairs)
        return out.getvalue()

    def test_name_rejects_labels_that_break_lines(self):
        """Имя с двоеточием, скобкой или переводом строки сломало бы разбор расшифровки (#138)."""
        path = Path(self.tmp.name) / "звонок.txt"
        path.write_text("[00:00:01] Говорящий 1: привет\n", encoding="utf-8")
        for bad in ("Иванов: директор", "Анна\nextra", "[Анна]"):
            with self.assertRaises(SystemExit):
                self.name(path, f"Говорящий 1={bad}")
        self.assertEqual(path.read_text(encoding="utf-8"), "[00:00:01] Говорящий 1: привет\n")

    def test_is_transcript(self):
        folder = Path(self.tmp.name)
        cases = {"звонок.txt": ("[00:00:01] Говорящий 1: привет\n\n[00:01:02] да\n", True),
                 "bom.txt": ("\ufeff[00:00:01] Говорящий 1: привет\n", True),
                 "live.txt": ("[10:00:00 собеседник] здравствуйте\n", True),
                 "два.txt": ("== a.mkv\n[00:00:01] привет\n== b.mkv\n[00:00:02] да\n", True),
                 "config.yaml": ("name: prod\ncurrent-context: prod\n", False),
                 "статья.md": ("[1] Иванов: статья\n", False),
                 "пустой.txt": ("", False)}
        for file, (text, expected) in cases.items():
            (folder / file).write_text(text, encoding="utf-8")
            self.assertEqual(speakers.is_transcript(folder / file), expected, file)

    def test_voices_of_same_named_record_do_not_count(self):
        """Отпечатки расшифровки calls/meeting.txt не делают расшифровкой project/meeting.md (#138)."""
        folder = Path(self.tmp.name)
        (folder / "calls").mkdir()
        (folder / "project").mkdir()
        real = folder / "calls" / "meeting.txt"
        records = models.voices() / "records"
        records.mkdir()
        (records / f"{speakers.record_key(real)}.json").write_text("{}", encoding="utf-8")
        other = folder / "project" / "meeting.md"
        other.write_text("current-context: prod\n", encoding="utf-8")
        self.assertFalse(speakers.is_transcript(other))

    def test_record_named_reference_keeps_reference(self):
        """Запись reference.wav: её отпечатки не затирают справочник голосов (reference.json)."""
        speakers.save_reference({"Иванов": [A.tolist()]})
        labeled = self.label("reference")
        self.assertEqual([who for _, who, _ in labeled], ["Иванов", "Говорящий 1", "Иванов"])
        self.assertEqual(speakers.load_reference(), {"Иванов": [A.tolist()]})
        self.assertTrue((models.voices() / "records" / "reference.json").exists())

    def test_name_then_fix_and_swap(self):
        transcript = Path(self.tmp.name) / "созвон.txt"
        key = speakers.record_key(transcript)
        lines = [f"[00:00:0{i}] {who}: {text}" for i, (_, who, text) in enumerate(self.label(key))]
        transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")
        report = self.name(transcript, "Говорящий 1=Иванов", "Говорящий 2=Петров")
        self.assertIn("реплик: 3", report)
        self.assertEqual(set(speakers.load_reference()), {"Иванов", "Петров"})
        # перепутали: обмен одной командой меняет местами и реплики, и голоса
        self.name(transcript, "Иванов=Петров", "Петров=Иванов")
        text = transcript.read_text(encoding="utf-8")
        self.assertEqual([line.split("] ")[1].split(":")[0] for line in text.splitlines()], ["Петров", "Иванов", "Петров"])
        reference = speakers.load_reference()
        self.assertEqual({who: len(vectors) for who, vectors in reference.items()}, {"Иванов": 1, "Петров": 1})
        self.assertEqual(np.argmax(reference["Петров"][0]), 0)  # голос первого говорящего ушёл к Петрову целиком
        # исправление имени: у прежнего человека голос не остаётся
        self.name(transcript, "Петров=Сидоров")
        self.assertEqual(set(speakers.load_reference()), {"Иванов", "Сидоров"})
        records = json.loads((models.voices() / "records" / f"{key}.json").read_text(encoding="utf-8"))
        self.assertEqual(set(records), {"Иванов", "Сидоров"})

    def test_same_name_in_two_folders_and_older_files(self):
        """Расшифровки с одним именем в разных каталогах не делят файл отпечатков; файл прежней версии
        (по одному имени) и файл перемещённой расшифровки находятся."""
        first, second = Path(self.tmp.name) / "а" / "созвон.txt", Path(self.tmp.name) / "б" / "созвон.txt"
        self.assertNotEqual(speakers.record_key(first), speakers.record_key(second))
        self.assertEqual(speakers.record_key(first), speakers.record_key(str(first)))
        self.label(speakers.record_key(first))
        self.assertTrue(speakers._record_path(speakers.record_key(first)).exists())
        self.assertEqual(speakers._record_path(speakers.record_key(second)).name,  # единственный с таким именем:
                         speakers._record_path(speakers.record_key(first)).name)   # расшифровку переместили
        self.label(speakers.record_key(second))
        self.assertNotEqual(speakers._record_path(speakers.record_key(first)),
                            speakers._record_path(speakers.record_key(second)))
        legacy = models.voices() / "встреча.json"  # до 0.7.0 - рядом со справочником, по имени
        legacy.write_text("{}", encoding="utf-8")
        self.assertEqual(speakers._record_path(speakers.record_key(Path(self.tmp.name) / "встреча.txt")), legacy)

    def test_name_unknown_speaker_is_error(self):
        transcript = Path(self.tmp.name) / "встреча.txt"
        transcript.write_text("[00:00:01] Говорящий 1: привет\n", encoding="utf-8")
        with self.assertRaises(SystemExit) as caught:
            self.name(transcript, "Говорящий 7=Иванов")
        self.assertIn("Говорящий 7", str(caught.exception))
        self.assertIn("Говорящий 1: привет", transcript.read_text(encoding="utf-8"))  # файл не тронут


if __name__ == "__main__":
    unittest.main()
