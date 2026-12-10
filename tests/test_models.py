"""Перенос моделей из прежнего каталога в кэш Hugging Face без скачивания."""

import hashlib
import json
import os
import sys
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


class DownloadTest(unittest.TestCase):
    """Файлы не с Hugging Face: закреплённые суммы, HF_HUB_OFFLINE, распаковка, неполный каталог (#48)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_every_non_hf_file_pinned(self):
        names = [models.VAD, "silero-v5_5_ru.pt", models.EMBEDDING.name,
                 *(f"{m.name}.tar.bz2" for m in models.ASR.values()),
                 *(f"{m[0].name}.tar.bz2" for m in models.VOICES.values())]
        self.assertEqual(sorted(names), sorted(models.SHA256))
        from bormotograf import tts

        self.assertTrue(tts.SILERO_URL.endswith("v5_5_ru.pt"))  # другая версия Silero - новая сумма

    def test_checksum_mismatch_rejected(self):
        source = self.root / "model.onnx"
        source.write_bytes(b"weights")
        target = self.root / "got"
        models._download(source.as_uri(), target, hashlib.sha256(b"weights").hexdigest())
        with self.assertRaises(OSError):
            models._download(source.as_uri(), target, hashlib.sha256(b"other").hexdigest())
        with mock.patch.dict(os.environ, {"BORMO_MODELS": str(self.root / "home")}), \
                mock.patch.dict(models.SHA256, {"vad.onnx": "0" * 64}):
            with self.assertRaises(OSError):
                models._file(models.home() / "vad.onnx", source.as_uri())
            self.assertEqual(list(models.home().iterdir()), [])  # подменённый файл не остался

    def test_offline_does_not_download(self):
        from huggingface_hub import constants

        source = self.root / "model.onnx"
        source.write_bytes(b"weights")
        with mock.patch.object(constants, "HF_HUB_OFFLINE", True):
            with self.assertRaises(SystemExit) as e:
                models._download(source.as_uri(), self.root / "got")
        self.assertIn("HF_HUB_OFFLINE", str(e.exception.code))
        self.assertFalse((self.root / "got").exists())

    def test_partial_espeak_data_incomplete(self):
        model = models.HfModel("voice", "org/voice", "c0ffee", ["voice.onnx", "espeak-ng-data/**"], "tts")
        data = self.root / "espeak-ng-data"
        data.mkdir()
        (self.root / "voice.onnx").write_bytes(b"x")
        (data / "phondata").write_bytes(b"x")
        self.assertFalse(models.complete(self.root, model))  # загрузку прервали на середине каталога
        for name in models.REQUIRED_IN["espeak-ng-data"]:
            (data / name).write_bytes(b"x")
        self.assertTrue(models.complete(self.root, model))

    def test_extract_without_data_filter(self):
        """Python до 3.10.12 и 3.11.4 без filter="data": пути наружу и ссылки отвергаются."""
        import io
        import tarfile

        def archive(*members):
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w") as tar:
                for name, kind in members:
                    info = tarfile.TarInfo(name)
                    info.type = kind
                    data = b"x" if kind == tarfile.REGTYPE else b""
                    info.size = len(data)
                    if kind == tarfile.SYMTYPE:
                        info.linkname = "/etc/passwd"
                    tar.addfile(info, io.BytesIO(data))
            buf.seek(0)
            return tarfile.open(fileobj=buf)

        old = SimpleNamespace(**{k: getattr(tarfile, k) for k in dir(tarfile) if k != "data_filter"})
        with mock.patch.object(models, "tarfile", old):
            models._extract(archive(("m/model.onnx", tarfile.REGTYPE)), self.root / "ok")
            self.assertTrue((self.root / "ok" / "m" / "model.onnx").is_file())
            for bad in (("../evil", tarfile.REGTYPE), ("m/link", tarfile.SYMTYPE)):
                with self.assertRaises(OSError):
                    models._extract(archive(bad), self.root / "bad")
        self.assertFalse((self.root / "evil").exists())



class WriteJsonTest(unittest.TestCase):
    @unittest.skipIf(sys.platform == "win32", "права файла - только в Linux и macOS")
    def test_private_file_owner_only(self):
        """Ключ доступа и отпечатки голосов: файл только для владельца, без окна с правами по умолчанию (#75)."""
        import stat

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "server.json"
            models.write_json(path, {"key": "секрет"}, private=True)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"key": "секрет"})
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])

if __name__ == "__main__":
    unittest.main()
