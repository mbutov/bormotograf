"""Перенос моделей из прежнего каталога в кэш Hugging Face без скачивания."""

import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from bormotograf import models


def remote_file(path, data, lfs):
    blob = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
    info = SimpleNamespace(sha256=hashlib.sha256(data).hexdigest()) if lfs else None
    return SimpleNamespace(path=path, size=len(data), blob_id=blob, lfs=info)


class ImportLegacyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cache = self.root / "hf"
        patcher = mock.patch.object(models, "hf_cache", return_value=self.cache)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)
        self.model = models.HfModel("voice", "org/voice", "c0ffee", ["voice.onnx", "tokens.txt", "data/**"], "tts")

    def test_matching_files_linked_others_left_for_download(self):
        legacy = self.root / "voice"
        (legacy / "data").mkdir(parents=True)
        (legacy / "voice.onnx").write_bytes(b"old model")  # в HF другая версия
        (legacy / "tokens.txt").write_bytes(b"a 1\n")
        (legacy / "data" / "ru_dict").write_bytes(b"dict")
        (legacy / "script.sh").write_bytes(b"echo")  # не из списка файлов модели
        remote = [remote_file("voice.onnx", b"new model", True), remote_file("tokens.txt", b"a 1\n", False),
                  remote_file("data/ru_dict", b"dict", True), remote_file("script.sh", b"echo", False)]
        self.assertEqual(models.import_legacy(self.model, legacy, remote), 2)
        snapshot = self.cache / "models--org--voice" / "snapshots" / "c0ffee"
        self.assertEqual((snapshot / "tokens.txt").read_bytes(), b"a 1\n")
        self.assertEqual((snapshot / "data" / "ru_dict").read_bytes(), b"dict")
        self.assertFalse((snapshot / "voice.onnx").exists())
        self.assertFalse((snapshot / "script.sh").exists())
        self.assertTrue((legacy / "tokens.txt").is_file())  # прежний каталог цел до конца переноса
        self.assertFalse(models.complete(snapshot, self.model))
        self.assertEqual(models.import_legacy(self.model, legacy, remote), 0)  # повтор - ничего нового
        if models.os.name != "nt":
            blob = (snapshot / "data" / "ru_dict").resolve()
            self.assertEqual(blob.name, hashlib.sha256(b"dict").hexdigest())
            self.assertEqual(blob.parent.name, "blobs")

    def test_single_file_model(self):
        model = models.HfModel("emb.onnx", "org/embeddings", "beef", ["emb.onnx"], "speaker")
        legacy = self.root / "emb.onnx"
        legacy.write_bytes(b"weights")
        remote = [remote_file("emb.onnx", b"weights", True), remote_file("other.onnx", b"x", True)]
        self.assertEqual(models.import_legacy(model, legacy, remote), 1)
        snapshot = self.cache / "models--org--embeddings" / "snapshots" / "beef"
        self.assertEqual((snapshot / "emb.onnx").read_bytes(), b"weights")
        self.assertTrue(models.complete(legacy, model))

    def test_hf_down_uses_complete_legacy_without_network(self):
        legacy_home = self.root / "bormo"
        (legacy_home / "voice" / "data").mkdir(parents=True)
        for name in ("voice.onnx", "tokens.txt"):
            (legacy_home / "voice" / name).write_bytes(b"x")
        with mock.patch.dict(os.environ, {"BORMO_MODELS": str(legacy_home)}):
            models._hf_down_marker().touch()
            with mock.patch("urllib.request.urlopen", side_effect=AssertionError("сеть")):
                self.assertIsNone(models._from_hf(self.model))


if __name__ == "__main__":
    unittest.main()
