"""Перенос моделей из прежнего каталога в кэш Hugging Face без скачивания."""

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from bormotograf.core import models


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

    def test_hf_down_espeak_from_archive_without_network(self):
        """Словарь espeak из архива: при недоступном HF его не спрашивают каждый раз (#142)."""
        home = self.root / "bormo"
        archived = home / "espeak-ng-data"
        archived.mkdir(parents=True)
        for name in models.REQUIRED_IN["espeak-ng-data"]:
            (archived / name).write_bytes(b"x")
        with mock.patch.dict(os.environ, {"BORMO_MODELS": str(home)}):
            models._hf_down_marker().touch()
            with mock.patch("urllib.request.urlopen", side_effect=AssertionError("сеть")), \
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
        source = self.root / "model.onnx"
        source.write_bytes(b"weights")
        target = self.root / "got"
        models.download(source.as_uri(), target, hashlib.sha256(b"weights").hexdigest())
        with self.assertRaises(OSError):
            models.download(source.as_uri(), target, hashlib.sha256(b"other").hexdigest())
        with mock.patch.dict(os.environ, {"BORMO_MODELS": str(self.root / "home")}), \
                mock.patch.dict(models.SHA256, {"vad.onnx": "0" * 64}):
            with self.assertRaises(OSError):
                models._file(models.home() / "vad.onnx", source.as_uri())
            self.assertEqual(list(models.home().iterdir()), [])  # подменённый файл не остался

    def test_certificates_checked_by_os(self):
        """Сертификаты проверяет ОС (truststore), как у huggingface_hub, а не только корни в хранилище (#94)."""
        import truststore

        with mock.patch("urllib.request.urlopen") as urlopen:
            models.urlopen("https://huggingface.co", 10)
        self.assertIsInstance(urlopen.call_args.kwargs["context"], truststore.SSLContext)
        source = self.root / "model.onnx"
        source.write_bytes(b"weights")
        models.download(source.as_uri(), self.root / "got")  # и file:// с этим контекстом открывается
        self.assertEqual((self.root / "got").read_bytes(), b"weights")

    def test_download_progress_without_terminal(self):
        """Агенту и в журнал фонового процесса - предупреждение и строка на каждые 10%, без \\r."""
        source = self.root / "model.onnx"
        source.write_bytes(b"x" * (20 << 20))
        with mock.patch("sys.stderr", io.StringIO()) as err:
            models.download(source.as_uri(), self.root / "got")
        lines = err.getvalue().splitlines()
        self.assertEqual(lines[0], f"скачиваю {source.as_uri()} - {models.LONG}")
        self.assertEqual(lines[1:], [f"  {n} / 20 МБ" for n in range(2, 21, 2)])
        self.assertNotIn("\r", err.getvalue())

    def test_cut_download_is_an_error(self):
        """Связь оборвалась: http.client отдаёт короткий ответ без ошибки - а это ошибка (#163)."""
        import contextlib
        import types

        class Short(io.BytesIO):
            headers = types.MappingProxyType({"Content-Length": str(2 << 20)})

        with mock.patch.object(models, "urlopen", return_value=contextlib.closing(Short(b"x" * (1 << 20)))), \
                mock.patch("sys.stderr", io.StringIO()), self.assertRaises(OSError) as e:
            models.download("https://example.org/model.onnx", self.root / "got")
        self.assertIn("оборвалась", str(e.exception))

    def test_offline_does_not_download(self):
        from huggingface_hub import constants

        source = self.root / "model.onnx"
        source.write_bytes(b"weights")
        with mock.patch.object(constants, "HF_HUB_OFFLINE", True):
            with self.assertRaises(SystemExit) as e:
                models.download(source.as_uri(), self.root / "got")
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
        with mock.patch.object(models, "home", return_value=self.home), \
                mock.patch.object(models, "RELEASES", self.root.as_uri()):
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

    def voice_release(self, root, name):
        """Файлы голоса, как в релизе voices-piper15, и их суммы."""
        release = root / "release"
        release.mkdir()
        config = {"espeak": {"voice": "ru"}, "num_speakers": 1, "audio": {"sample_rate": 22050},
                  "phoneme_id_map": {"_": [0], "a": [14]}}
        files = {f"ru_RU-{name}-medium.onnx": b"model", f"ru_RU-{name}-medium.onnx.json": json.dumps(config).encode(),
                 f"ru_RU-{name}-medium.MODEL_CARD": b"License: CC0"}
        for file, data in files.items():
            (release / file).write_bytes(data)
        sums = {file: hashlib.sha256(data).hexdigest() for file, data in files.items()}
        return release, sums

    def test_hf_down_voice_from_github(self):
        """HF недоступен - голос из релиза проекта на GitHub, с проверкой сумм (#93)."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            release, sums = self.voice_release(root, "x")
            model = models.HfModel("piper-ru_RU-x-medium", models.PIPER_REPO, "c0ffee" * 7,
                                   ["ru/ru_RU/x/medium/ru_RU-x-medium.onnx"], None)
            with mock.patch.dict(os.environ, {"BORMO_MODELS": str(root / "home")}), \
                    mock.patch.object(models, "_from_hf", return_value=None), \
                    mock.patch.object(models, "espeak_data", return_value=root / "espeak-ng-data"), \
                    mock.patch.object(models, "VOICES_RELEASE", release.as_uri()), \
                    mock.patch.dict(models.PIPER_SHA256, {"x": sums["ru_RU-x-medium.onnx"]}), \
                    mock.patch.dict(models.SHA256, {k: v for k, v in sums.items() if not k.endswith(".onnx")}):
                files = models.piper_files("x", model)
                self.assertTrue(files.model.read_bytes().startswith(b"model"))
                self.assertEqual((files.model.parent / "MODEL_CARD").read_text(encoding="utf-8"), "License: CC0")
                self.assertEqual([p.name for p in (root / "home").iterdir()], ["piper"])  # временные удалены
                # и GitHub недоступен (здесь - подменённый файл): ошибка с причиной, без голоса
                (release / "ru_RU-x-medium.onnx.json").write_bytes(b"{}")
                import shutil

                shutil.rmtree(files.model.parent)
                with self.assertRaises(SystemExit) as e:
                    models.piper_files("x", model)
                self.assertIn("GitHub", str(e.exception.code))
                self.assertIn("HF_ENDPOINT", str(e.exception.code))
                self.assertEqual([p.name for p in (root / "home" / "piper").iterdir()], [])


if __name__ == "__main__":
    unittest.main()
