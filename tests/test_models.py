"""Каталог моделей: откуда берутся, что считается скачанным, запасные источники; сама загрузка - test_fetch.py."""

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from hubserver import HubServer

from bormotograf.core import models


class LegacyTest(unittest.TestCase):
    """Прежний каталог моделей bormo и недоступный Hugging Face."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        patcher = mock.patch.dict(os.environ, {"HF_HUB_CACHE": str(self.root / "hf")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)
        self.model = models.HfModel("voice", "org/voice", "c0ffee", ["voice.onnx", "tokens.txt", "data/**"], "tts")

    def test_hf_down_uses_complete_legacy_without_network(self):
        legacy_home = self.root / "bormo"
        (legacy_home / "voice" / "data").mkdir(parents=True)
        for name in ("voice.onnx", "tokens.txt"):
            (legacy_home / "voice" / name).write_bytes(b"x")
        with mock.patch.dict(os.environ, {"BORMO_MODELS": str(legacy_home)}):
            models._hf_down_marker().touch()
            with mock.patch.object(models.fetch, "_run", side_effect=AssertionError("сеть")):
                self.assertIsNone(models._from_hf(self.model))

    def test_hf_down_espeak_from_archive_without_network(self):
        """Словарь espeak из архива: при недоступном HF его не спрашивают каждый раз (#142)."""
        home = self.root / "bormo"
        archived = home / "espeak-ng-data"
        archived.mkdir(parents=True)
        for name in models.REQUIRED_IN["espeak-ng-data"]:
            (archived / name).write_bytes(b"x")
        with mock.patch.dict(os.environ, {"BORMO_MODELS": str(home)}):
            models._hf_down_marker().touch()
            with mock.patch.object(models.fetch, "_run", side_effect=AssertionError("сеть")), \
                    mock.patch.object(models, "_from_hf", side_effect=AssertionError("HF")):
                self.assertEqual(models.espeak_data(), archived)


class DownloadTest(unittest.TestCase):
    """Файлы не с Hugging Face: закреплённые суммы, HF_HUB_OFFLINE, распаковка, неполный каталог (#48)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_every_non_hf_file_pinned(self):
        names = [models.VAD, "silero-v5_5_ru.pt", models.EMBEDDING.name,
                 *(f"{m.name}.tar.bz2" for m in models.ASR.values()),
                 *(f"{m[0].name}.tar.bz2" for m in models.VOICES.values() if m[0].release),
                 "espeak-ng-data.tar.bz2",
                 *(f"ru_RU-{n}-medium.{ext}" for n in models.PIPER_SHA256 for ext in ("onnx.json", "MODEL_CARD"))]
        self.assertEqual(sorted(names), sorted(models.SHA256))
        # голоса Piper 1.5 - с Hugging Face, но сверяются сами: файл модели меняется при переводе
        self.assertEqual(sorted(models.PIPER_SHA256),
                         sorted(n for n, m in models.VOICES.items() if m[0].repo == models.PIPER_REPO))
        from bormotograf.voice import tts

        self.assertTrue(tts.SILERO_URL.endswith("v5_5_ru.pt"))  # другая версия Silero - новая сумма

    def test_checksum_mismatch_rejected(self):
        with HubServer({"model.onnx": b"weights"}) as server:
            url, target = f"{server.url}/model.onnx", self.root / "got"
            models.download(url, target, hashlib.sha256(b"weights").hexdigest())
            self.assertEqual(target.read_bytes(), b"weights")
            with self.assertRaises(OSError) as e:
                models.download(url, target, hashlib.sha256(b"other").hexdigest())
            self.assertIn("контрольная сумма", str(e.exception))
            with mock.patch.dict(os.environ, {"BORMO_MODELS": str(self.root / "home")}), \
                    mock.patch.dict(models.SHA256, {"vad.onnx": "0" * 64}):
                with self.assertRaises(OSError):
                    models._file(models.home() / "vad.onnx", url)
                self.assertEqual(list(models.home().iterdir()), [])  # подменённый файл не остался

    def test_offline_does_not_download(self):
        with mock.patch.dict(os.environ, {"HF_HUB_OFFLINE": "1"}):
            with self.assertRaises(SystemExit) as e:
                models.download("https://example.org/model.onnx", self.root / "got")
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
        """Python до 3.11.4 без filter="data": пути наружу и ссылки отвергаются."""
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


def closed_rights(path):
    """Права закрыты для других - сами права: в Windows - без группы "Пользователи", иначе - без группы и прочих."""
    if sys.platform != "win32":
        return "" if path.stat().st_mode & 0o077 else oct(path.stat().st_mode)
    with tempfile.TemporaryDirectory() as tmp:
        saved = Path(tmp) / "acl"
        subprocess.run(["icacls", str(path), "/save", str(saved)], capture_output=True, check=True)
        sddl = saved.read_text(encoding="utf-16-le")
    return "" if ";;;BU)" in sddl else sddl


class ModelRightsTest(unittest.TestCase):
    """Готовый каталог модели - с обычными правами: скачанное администратором читает и пользователь (#253)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        if sys.platform == "win32":  # каталог теста закрыт сам, домашний - как у пользователя
            subprocess.run(["icacls", str(self.home), "/inheritance:r", "/grant", "*S-1-5-32-545:(OI)(CI)F"],
                           capture_output=True, check=True)

    def test_archive(self):
        source = self.root / "model-x"
        source.mkdir()
        (source / "a.onnx").write_bytes(b"a")
        (self.root / "rel").mkdir()
        with tarfile.open(self.root / "rel" / "model-x.tar.bz2", "w:bz2") as tar:
            tar.add(source, "model-x")
        files = {"rel/model-x.tar.bz2": (self.root / "rel" / "model-x.tar.bz2").read_bytes()}
        with HubServer(files) as server, mock.patch.object(models, "home", return_value=self.home), \
                mock.patch.object(models, "RELEASES", server.url):
            path = models._archive("rel", "model-x")
        self.assertEqual(closed_rights(path / "a.onnx"), "")
        self.assertEqual([p.name for p in self.home.iterdir()], ["model-x"])

    def test_piper(self):
        source, target = self.root / "src", self.home / "piper" / "ru_RU-x-medium"
        source.mkdir()
        (source / "ru_RU-x-medium.onnx").write_bytes(b"model")
        config = {"espeak": {"voice": "ru"}, "num_speakers": 1, "audio": {"sample_rate": 22050}, "phoneme_id_map": {}}
        (source / "ru_RU-x-medium.onnx.json").write_text(json.dumps(config), encoding="utf-8")
        (source / "MODEL_CARD").write_text("License: CC0", encoding="utf-8")
        with mock.patch.dict(models.PIPER_SHA256, {"x": hashlib.sha256(b"model").hexdigest()}):
            models._convert_piper(source, "x", target)
        self.assertEqual(closed_rights(target), "")
        self.assertEqual(closed_rights(target / "model.onnx"), "")


class PiperConvertTest(unittest.TestCase):
    """Голос Piper 1.5 в формат sherpa-onnx (#78)."""

    def test_metadata_is_protobuf_field_14(self):
        """Байты разбираются как ModelProto.metadata_props: поле 14, внутри key = 1 и value = 2."""
        data = models.onnx_metadata({"comment": "piper", "n_speakers": 1, "длинное": "x" * 200})

        def varint(buf, pos):
            value, shift = 0, 0
            while True:
                byte = buf[pos]
                value, pos, shift = value | (byte & 0x7F) << shift, pos + 1, shift + 7
                if not byte & 0x80:
                    return value, pos

        def field(buf, pos, number):
            self.assertEqual(buf[pos], number << 3 | 2)  # поле с длиной
            size, pos = varint(buf, pos + 1)
            return buf[pos:pos + size], pos + size

        entries, i = [], 0
        while i < len(data):
            entry, i = field(data, i, 14)
            key, j = field(entry, 0, 1)
            value, j = field(entry, j, 2)
            self.assertEqual(j, len(entry))
            entries.append((key.decode(), value.decode()))
        self.assertEqual(entries, [("comment", "piper"), ("n_speakers", "1"), ("длинное", "x" * 200)])

    def test_convert(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp) / "src", Path(tmp) / "piper" / "ru_RU-x-medium"
            source.mkdir()
            (source / "ru_RU-x-medium.onnx").write_bytes(b"model")
            config = {"espeak": {"voice": "ru"}, "num_speakers": 1, "audio": {"sample_rate": 22050},
                      "inference": {"noise_scale": 0.5, "noise_w": 0.333},
                      "phoneme_id_map": {"_": [0], "a": [14], "aɪ": [161], " ": [3]}}
            (source / "ru_RU-x-medium.onnx.json").write_text(json.dumps(config), encoding="utf-8")
            (source / "MODEL_CARD").write_text("License: CC0", encoding="utf-8")
            with self.assertRaises(SystemExit):  # сумма не совпала - не берём
                with mock.patch.dict(models.PIPER_SHA256, {"x": "0" * 64}):
                    models._convert_piper(source, "x", target)
            self.assertFalse(target.exists())
            with mock.patch.dict(models.PIPER_SHA256, {"x": hashlib.sha256(b"model").hexdigest()}):
                models._convert_piper(source, "x", target)
            self.assertTrue((target / "model.onnx").read_bytes().startswith(b"model\x72"))
            # дифтонг одним символом sherpa-onnx не читает - его нет
            self.assertEqual((target / "tokens.txt").read_text(encoding="utf-8"), "_ 0\na 14\n  3\n")
            self.assertEqual(models._inference(target / "config.json")["noise_w"], 0.333)
            self.assertTrue((target / "MODEL_CARD").is_file())
            self.assertEqual([p.name for p in target.parent.iterdir()], ["ru_RU-x-medium"])  # без временных

    def test_hf_down_voice_from_github(self):
        """HF недоступен - голос из релиза проекта на GitHub, с проверкой сумм (#93)."""
        config = {"espeak": {"voice": "ru"}, "num_speakers": 1, "audio": {"sample_rate": 22050},
                  "phoneme_id_map": {"_": [0], "a": [14]}}
        files = {"ru_RU-x-medium.onnx": b"model", "ru_RU-x-medium.onnx.json": json.dumps(config).encode(),
                 "ru_RU-x-medium.MODEL_CARD": b"License: CC0"}
        sums = {file: hashlib.sha256(data).hexdigest() for file, data in files.items()}
        model = models.HfModel("piper-ru_RU-x-medium", models.PIPER_REPO, "c0ffee" * 7,
                               ["ru/ru_RU/x/medium/ru_RU-x-medium.onnx"], None)
        with tempfile.TemporaryDirectory() as tmp, HubServer(files) as server:
            root = Path(tmp)
            with mock.patch.dict(os.environ, {"BORMO_MODELS": str(root / "home")}), \
                    mock.patch.object(models, "_from_hf", return_value=None), \
                    mock.patch.object(models, "espeak_data", return_value=root / "espeak-ng-data"), \
                    mock.patch.object(models, "VOICES_RELEASE", server.url), \
                    mock.patch.dict(models.PIPER_SHA256, {"x": sums["ru_RU-x-medium.onnx"]}), \
                    mock.patch.dict(models.SHA256, {k: v for k, v in sums.items() if not k.endswith(".onnx")}):
                voice = models.piper_files("x", model)
                self.assertTrue(voice.model.read_bytes().startswith(b"model"))
                self.assertEqual((voice.model.parent / "MODEL_CARD").read_text(encoding="utf-8"), "License: CC0")
                self.assertEqual([p.name for p in (root / "home").iterdir()], ["piper"])  # временные удалены
                # и GitHub недоступен (здесь - подменённый файл): ошибка с причиной, без голоса
                server.files["ru_RU-x-medium.onnx.json"] = b"{}"
                shutil.rmtree(voice.model.parent)
                with self.assertRaises(SystemExit) as e:
                    models.piper_files("x", model)
                self.assertIn("GitHub", str(e.exception.code))
                self.assertIn("HF_ENDPOINT", str(e.exception.code))
                self.assertEqual([p.name for p in (root / "home" / "piper").iterdir()], [])


if __name__ == "__main__":
    unittest.main()
