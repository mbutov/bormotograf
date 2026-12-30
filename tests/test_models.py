"""Каталог моделей: откуда берутся, что считается скачанным, запасные источники; сама загрузка - test_fetch.py."""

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
from unittest import mock

from hubserver import REVISION, HubServer, ask, catalog, hub, web

from bormotograf.core import helper, models

ESPEAK = ("phondata", "phonindex", "phontab", "intonations", "ru_dict", "en_dict", "lang", "voices")
ASR = ("encoder.int8.onnx", "decoder.onnx", "joiner.onnx", "tokens.txt")
CONFIG = json.dumps({"espeak": {"voice": "ru"}, "num_speakers": 1, "audio": {"sample_rate": 22050},
                     "inference": {"noise_scale": 0.5, "noise_w": 0.333},
                     "phoneme_id_map": {"_": [0], "a": [14], "aɪ": [161], " ": [3]}}).encode()
VOICE = "ru_RU-x-medium.onnx"
PIPER = {f"ru/{VOICE}": b"model of voice", f"ru/{VOICE}.json": CONFIG, "ru/MODEL_CARD": b"License: CC0"}


def packed(name, files):
    """Архив tar.bz2 с каталогом name."""
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:bz2") as tar:
        for file in files:
            info = tarfile.TarInfo(f"{name}/{file}")
            info.size = 1
            tar.addfile(info, io.BytesIO(b"x"))
    return data.getvalue()


def closed_rights(path):
    """Права закрыты для других - сами права: в Windows - без группы "Пользователи", иначе - без группы и прочих."""
    if sys.platform != "win32":
        return "" if path.stat().st_mode & 0o077 else oct(path.stat().st_mode)
    with tempfile.TemporaryDirectory() as tmp:
        saved = Path(tmp) / "acl"
        subprocess.run(["icacls", str(path), "/save", str(saved)], capture_output=True, check=True)
        sddl = saved.read_text(encoding="utf-16-le")
    return "" if ";;;BU)" in sddl else sddl


@unittest.skipUnless(helper.path(), "нет помощника bormotograf")
class ModelTest(unittest.TestCase):
    """Команда `model` помощника на своём каталоге и сервере; репозиторий на нём - org/model."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        if sys.platform == "win32":  # каталог теста закрыт сам, домашний - как у пользователя
            subprocess.run(["icacls", str(self.home), "/inheritance:r", "/grant", "*S-1-5-32-545:(OI)(CI)F"],
                           capture_output=True, check=True)
        patcher = mock.patch.dict(os.environ, {"HF_HUB_CACHE": str(self.root / "hf"), "BORMO_MODELS": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("HF_HUB_OFFLINE", None)

    def serve(self, files, **known):
        """Сервер с files; known - модели каталога, с адресом сервера в аргументе."""
        server = HubServer(files)
        server.__enter__()
        self.addCleanup(server.__exit__)
        patcher = mock.patch.dict(os.environ, catalog(self.root / "catalog.json",
                                                      **{name: model(server.url) for name, model in known.items()}))
        patcher.start()
        self.addCleanup(patcher.stop)
        return server

    def asr(self, archive):
        """Модель распознавания: в репозитории её нет, архив на "GitHub" - archive."""
        return lambda url: {"x": {"hub": hub(list(ASR), "model-x"), "archive": web(url, "model-x.tar.bz2", archive)}}

    def voice(self, on_github=PIPER):
        """Голос Piper 1.5; on_github - что обещают суммы запасного источника."""
        return lambda url: {"x": {"format": "piper", "hub": hub(list(on_github), "piper-x"), "github": [
            web(url, path.split("/")[1], data) for path, data in on_github.items()]}}

    def espeak(self, _url):
        return {"hub": hub(["espeak-ng-data/**"], "espeak"),
                "archive": {"name": "espeak-ng-data.tar.bz2", "url": "", "sha256": ""}}

    def espeak_here(self):
        """Словарь, распакованный из архива раньше."""
        folder = self.home / "espeak-ng-data"
        folder.mkdir()
        for name in ESPEAK:
            (folder / name).write_bytes(b"x")
        return folder

    def hub_down(self):
        (self.home / "hf-unavailable").touch()

    def left(self):
        return sorted(p.name for p in self.home.iterdir() if p.name != "hf-unavailable")

    def test_hf_down_uses_complete_legacy_without_network(self):
        legacy = self.home / "model-x"
        legacy.mkdir()
        for name in ASR:
            (legacy / name).write_bytes(b"x")
        self.hub_down()
        server = self.serve({}, asr=self.asr(b""))
        answer, errors = ask("model", "asr", "x")
        self.assertEqual(Path(answer["tokens"]), legacy / "tokens.txt")
        self.assertEqual((errors, server.tokens), ("", []))  # к серверу не обращались

    def test_archive_when_hf_unavailable(self):
        """Запасной источник: каталог из архива, с обычными правами: скачанное администратором читает и
        пользователь (#253)."""
        archive = packed("model-x", ASR)
        self.serve({"model-x.tar.bz2": archive}, asr=self.asr(archive))
        answer, errors = ask("model", "asr", "x")
        self.assertIn("# Hugging Face недоступен", errors)
        self.assertEqual(Path(answer["encoder"]).read_bytes(), b"x")
        self.assertEqual(closed_rights(Path(answer["encoder"])), "")
        self.assertEqual(self.left(), ["model-x"])

    def test_replaced_archive_rejected(self):
        self.serve({"model-x.tar.bz2": b"other"}, asr=self.asr(packed("model-x", ASR)))
        with self.assertRaises(OSError) as e:
            models.gigaam("x")
        self.assertIn("контрольная сумма", str(e.exception))
        self.assertEqual(self.left(), [])

    def test_partial_legacy_replaced(self):
        """Прерванная прежней версией распаковка - не модель."""
        (self.home / "model-x").mkdir()
        (self.home / "model-x" / "tokens.txt").write_bytes(b"old")
        archive = packed("model-x", ASR)
        self.serve({"model-x.tar.bz2": archive}, asr=self.asr(archive))
        with mock.patch.dict(os.environ, {"HF_HUB_OFFLINE": "1"}), self.assertRaises(SystemExit) as e:
            models.gigaam("x")
        self.assertIn("скачана не полностью", str(e.exception))
        answer, _ = ask("model", "asr", "x")
        self.assertEqual(Path(answer["tokens"]).read_bytes(), b"x")

    def test_single_file(self):
        server = self.serve({"vad.onnx": b"weights"}, vad=lambda url: web(url, "vad.onnx", b"weights"))
        self.assertEqual(Path(models.vad()), self.home / "vad.onnx")
        self.assertEqual((self.home / "vad.onnx").read_bytes(), b"weights")
        models.vad()
        self.assertEqual(server.requests, ["vad.onnx"])

    def test_replaced_file_rejected(self):
        self.serve({"vad.onnx": b"other"}, vad=lambda url: web(url, "vad.onnx", b"weights"))
        with self.assertRaises(OSError) as e:
            models.vad()
        self.assertIn("контрольная сумма", str(e.exception))
        self.assertEqual(self.left(), [])

    def test_offline_does_not_download(self):
        server = self.serve({"vad.onnx": b"weights"}, vad=lambda url: web(url, "vad.onnx", b"weights"))
        for value in ("1", "ON", "true"):
            with mock.patch.dict(os.environ, {"HF_HUB_OFFLINE": value}), self.assertRaises(SystemExit) as e:
                models.vad()
            self.assertIn("HF_HUB_OFFLINE", str(e.exception))
        self.assertEqual(server.requests, [])
        with mock.patch.dict(os.environ, {"HF_HUB_OFFLINE": "0"}):
            models.vad()

    def test_unknown_names(self):
        for find, known in ((models.gigaam, models.ASR), (models.voice, models.VOICES)):
            with self.assertRaises(SystemExit) as e:
                find("никто")
            self.assertIn("никто, есть: ", str(e.exception))
            self.assertEqual(set(str(e.exception).split("есть: ")[1].split(", ")), set(known))

    def check_voice(self, answer):
        self.assertTrue(Path(answer["model"]).read_bytes().startswith(b"model of voice\x72"))
        # дифтонг одним символом sherpa-onnx не читает - его нет
        self.assertEqual(sorted(Path(answer["tokens"]).read_text(encoding="utf-8").splitlines()),
                         ["  3", "_ 0", "a 14"])
        self.assertEqual((answer["noise"], answer["noise_w"], answer["length"]), (0.5, 0.333, 1.0))
        folder = Path(answer["model"]).parent
        self.assertEqual((folder / "MODEL_CARD").read_text(encoding="utf-8"), "License: CC0")
        self.assertEqual(closed_rights(folder), "")
        self.assertEqual(closed_rights(folder / "model.onnx"), "")
        self.assertEqual([p.name for p in folder.parent.iterdir()], [f"ru_RU-x-medium-{REVISION}"])  # без временных

    def test_voice_converted(self):
        """Голос Piper 1.5 в формат sherpa-onnx (#78)."""
        everything = {**PIPER, **{f"espeak-ng-data/{name}": b"x" for name in ESPEAK}}
        server = self.serve(everything, voices=self.voice(), espeak=self.espeak)
        self.check_voice(models.voice("x"))
        asked = len(server.tokens)
        self.check_voice(models.voice("x"))
        self.assertEqual(len(server.tokens), asked)
        self.assertEqual(self.left(), ["piper"])

    def test_voice_from_read_only_cache(self):
        """Файлы в кэше Hugging Face - только для чтения: голос переводится, его файлы - обычные."""
        self.serve({**PIPER, **{f"espeak-ng-data/{name}": b"x" for name in ESPEAK}}, voices=self.voice(),
                   espeak=self.espeak)
        folder = Path(models.voice("x")["model"]).parent
        shutil.rmtree(folder)
        for file in (self.root / "hf").rglob("*"):
            if file.is_file():
                file.chmod(0o444)
                self.addCleanup(file.chmod, 0o644)  # Windows не удаляет файл только для чтения
        self.check_voice(models.voice("x"))
        self.assertTrue(all(os.access(file, os.W_OK) for file in folder.iterdir()))

    def test_voice_not_pinned_rejected(self):
        """В репозитории не тот голос, что закреплён: не берём."""
        self.serve({**PIPER, f"ru/{VOICE}": b"another voice"}, voices=self.voice(), espeak=self.espeak)
        with self.assertRaises(SystemExit) as e:
            models.voice("x")
        self.assertIn("не совпадает с закреплённой суммой", str(e.exception))
        self.assertEqual(self.left(), [])

    def test_hf_down_voice_from_github(self):
        """HF недоступен - голос из релиза проекта на GitHub (#93), словарь - распакованный раньше: HF не
        спрашивается при каждой загрузке голоса (#142)."""
        espeak = self.espeak_here()
        github = {path.split("/")[1]: data for path, data in PIPER.items()}
        server = self.serve(github, voices=self.voice(), espeak=self.espeak)
        answer = models.voice("x")
        self.check_voice(answer)
        self.assertEqual(Path(answer["espeak"]), espeak)
        asked = len(server.tokens)
        models.voice("x")
        self.assertEqual(len(server.tokens), asked)
        self.assertEqual(self.left(), ["espeak-ng-data", "piper"])  # временные удалены

    def test_both_sources_down(self):
        self.serve({VOICE: b"model of voice", f"{VOICE}.json": b"{}"}, voices=self.voice(), espeak=self.espeak)
        with self.assertRaises(SystemExit) as e:
            models.voice("x")
        self.assertIn("GitHub", str(e.exception))
        self.assertIn("HF_ENDPOINT", str(e.exception))
        self.assertEqual(self.left(), [])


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
