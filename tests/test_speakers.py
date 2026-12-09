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

    def test_record_named_reference_keeps_reference(self):
        """Запись reference.wav: её отпечатки не затирают справочник голосов (reference.json)."""
        speakers.save_reference({"Иванов": [A.tolist()]})
        labeled = self.label("reference")
        self.assertEqual([who for _, who, _ in labeled], ["Иванов", "Говорящий 1", "Иванов"])
        self.assertEqual(speakers.load_reference(), {"Иванов": [A.tolist()]})
        self.assertTrue((models.voices() / "records" / "reference.json").exists())

    def test_name_then_fix_and_swap(self):
        transcript = Path(self.tmp.name) / "созвон.txt"
        lines = [f"[00:00:0{i}] {who}: {text}" for i, (_, who, text) in enumerate(self.label("созвон"))]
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
        records = json.loads((models.voices() / "records" / "созвон.json").read_text(encoding="utf-8"))
        self.assertEqual(set(records), {"Иванов", "Сидоров"})

    def test_name_unknown_speaker_is_error(self):
        transcript = Path(self.tmp.name) / "встреча.txt"
        transcript.write_text("[00:00:01] Говорящий 1: привет\n", encoding="utf-8")
        with self.assertRaises(SystemExit) as caught:
            self.name(transcript, "Говорящий 7=Иванов")
        self.assertIn("Говорящий 7", str(caught.exception))
        self.assertIn("Говорящий 1: привет", transcript.read_text(encoding="utf-8"))  # файл не тронут


if __name__ == "__main__":
    unittest.main()
