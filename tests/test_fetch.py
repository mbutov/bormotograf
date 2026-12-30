"""Загрузка помощником: общий кэш Hugging Face, докачка, суммы, сбои сети (#235)."""

import hashlib
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from hubserver import REVISION, HubServer, ask, catalog, digest, finish, hub, start

from bormotograf.core import fetch, helper, models

BIG = bytes(range(256)) * 4096 * 3  # 3 МБ
FILES = {"voice.onnx": BIG, "tokens.txt": b"a 1\n", "data/ru_dict": b"dictionary", "data/!v/Alex": b"alex",
         "data/!v/copy": b"alex", "script.sh": b"echo"}
WANTED = ["voice.onnx", "tokens.txt", "data/**"]


@unittest.skipUnless(helper.path(), "нет помощника bormotograf")
class FetchTest(unittest.TestCase):
    """Модель из одного репозитория, без запасного источника: такая у bormo - ударения."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.use(WANTED)
        for name in ("HF_TOKEN", "HF_HUB_DISABLE_SYMLINKS", "HF_HUB_OFFLINE"):
            os.environ.pop(name, None)

    def use(self, files):
        """Файлы модели - files."""
        env = {"HF_HUB_CACHE": str(self.root / "hf"), "BORMO_MODELS": str(self.home),
               **catalog(self.root / "catalog.json", stress=hub(files))}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def get(self, *options):
        """stderr команды; модель должна найтись."""
        answer, errors = ask("model", *options, "stress")
        self.assertEqual(Path(answer["folder"]), self.snapshot)
        return errors

    def refused(self, *options):
        """stderr команды; модели нет."""
        answer, errors = ask("model", *options, "stress")
        self.assertIsNone(answer)
        self.assertIn("# Hugging Face недоступен: ", errors)
        return errors

    @property
    def snapshot(self):
        return self.root / "hf" / "models--org--model" / "snapshots" / REVISION

    @property
    def blobs(self):
        return self.snapshot.parent.parent / "blobs"

    def check_snapshot(self):
        found = {p.relative_to(self.snapshot).as_posix(): p.read_bytes()
                 for p in self.snapshot.rglob("*") if p.is_file()}
        self.assertEqual(found, {name: data for name, data in FILES.items() if name != "script.sh"})
        left = [p.name for p in self.blobs.iterdir() if p.suffix]
        self.assertEqual(left, [])  # ни недокачанного, ни временного

    def test_snapshot_in_shared_cache(self):
        with HubServer(FILES) as server:
            self.get()
            self.check_snapshot()
            self.assertEqual(sorted(server.requests), ["data/!v/Alex", "data/ru_dict", "tokens.txt", "voice.onnx"])
            self.get()  # всё на месте - содержимое не запрашивается
            self.assertEqual(len(server.requests), 4)
        if sys.platform != "win32":  # раскладка huggingface_hub: ссылки на blobs/СУММА
            pointer = self.snapshot / "data" / "!v" / "Alex"
            self.assertTrue(pointer.is_symlink())
            self.assertFalse(os.path.isabs(os.readlink(pointer)))
            self.assertEqual(pointer.resolve(), (self.blobs / digest(b"alex")).resolve())

    def test_without_symlinks(self):
        """Windows без режима разработчика: файлы - в самом snapshots, blobs пуст."""
        with HubServer(FILES), mock.patch.dict(os.environ, {"HF_HUB_DISABLE_SYMLINKS": "1"}):
            self.get()
            self.check_snapshot()
            self.assertFalse(any(p.is_symlink() for p in self.snapshot.rglob("*")))
            self.assertEqual(list(self.blobs.iterdir()), [])
            self.get()

    def test_resumed_after_cut(self):
        """Связь оборвалась - продолжение с того же места, а не ошибка и не скачивание заново (#163)."""
        with HubServer({"voice.onnx": BIG}, cut=2) as server:
            self.use(["voice.onnx"])
            self.get()
            self.assertEqual((self.snapshot / "voice.onnx").read_bytes(), BIG)
            self.assertEqual(server.ranges, [None, f"bytes={len(BIG) // 2}-", f"bytes={len(BIG) * 3 // 4}-"])

    def test_resumed_by_next_run(self):
        part = self.blobs / f"{digest(BIG)}.incomplete"
        part.parent.mkdir(parents=True)
        part.write_bytes(BIG[:1000])
        with HubServer(FILES) as server:
            self.get()
            self.check_snapshot()
            self.assertIn("bytes=1000-", server.ranges)

    def test_spoiled_beginning_discarded(self):
        part = self.blobs / f"{digest(BIG)}.incomplete"
        part.parent.mkdir(parents=True)
        part.write_bytes(bytes(5000))
        with HubServer(FILES):
            self.get()
            self.check_snapshot()

    def test_wrong_content_rejected(self):
        with HubServer(FILES, broken=True):
            self.assertIn("контрольная сумма", self.refused())
        self.assertFalse(self.snapshot.exists())  # прерванная загрузка не похожа на готовую модель

    def test_server_busy(self):
        with HubServer({"voice.onnx": BIG}, failing=1):
            self.use(["voice.onnx"])
            self.get()
            self.assertEqual((self.snapshot / "voice.onnx").read_bytes(), BIG)

    def test_mirror_without_sums(self):
        with HubServer(FILES, plain=True):
            self.get()
            self.check_snapshot()

    def test_missing_file(self):
        with HubServer({"tokens.txt": b"a 1\n"}):
            self.assertIn("voice.onnx", self.refused())

    def test_unavailable(self):
        with HubServer({}) as server:
            url = server.url
        with mock.patch.dict(os.environ, {"HF_ENDPOINT": url, "NO_PROXY": "127.0.0.1"}):
            started = time.time()
            self.refused()
        self.assertLess(time.time() - started, 5)  # запасной источник не ждёт повторов

    def test_stalled_connection(self):
        self.use(["voice.onnx"])
        with HubServer({"voice.onnx": BIG}, hang=True):
            started = time.time()
            self.assertIn("нет ответа 1 с", self.refused("--timeout", 1))
        self.assertLess(time.time() - started, 5)

    def test_token_for_mirror(self):
        with HubServer(FILES) as server, mock.patch.dict(os.environ, {"HF_TOKEN": "abc"}):
            self.get()
            self.assertEqual(set(server.tokens), {"Bearer abc"})

    def test_legacy_files_linked_others_downloaded(self):
        """Модель, скачанная прежними версиями: совпавшее по сумме не скачивается, прежний каталог убран."""
        legacy = self.home / "model"
        (legacy / "data").mkdir(parents=True)
        (legacy / "voice.onnx").write_bytes(b"old model")  # в репозитории другая версия
        (legacy / "tokens.txt").write_bytes(b"a 1\n")
        (legacy / "data" / "ru_dict").write_bytes(b"dictionary")
        (legacy / "script.sh").write_bytes(b"echo")  # не из списка файлов модели
        with HubServer(FILES) as server:
            self.assertIn("в кэш Hugging Face перенесено файлов - 2", self.get())
            self.check_snapshot()
            self.assertEqual(sorted(server.requests), ["data/!v/Alex", "voice.onnx"])
        self.assertEqual(list(self.home.iterdir()), [])

    def test_legacy_single_file(self):
        name = "voice.onnx"
        (self.home / name).write_bytes(BIG)
        one = catalog(self.root / "catalog.json", stress=hub([name], name=name))
        with HubServer(FILES) as server, mock.patch.dict(os.environ, one):
            self.get()
            self.assertEqual(server.requests, [])
        self.assertEqual((self.snapshot / name).read_bytes(), BIG)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_two_programs_at_once(self):
        """Ту же модель скачивают сразу трое: содержимое скачивается один раз."""
        with HubServer(FILES) as server:
            for process in [start("model", "stress") for _ in range(3)]:
                answer, _ = finish(process)
                self.assertEqual(Path(answer["folder"]), self.snapshot)
            self.check_snapshot()
            self.assertEqual(server.requests.count("voice.onnx"), 1)

    def test_lock_shared_with_other_programs(self):
        """Файл держит другая программа (замок huggingface_hub) - ждём и берём готовое."""
        lock = self.root / "hf" / ".locks" / "models--org--model" / f"{digest(BIG)}.lock"
        lock.parent.mkdir(parents=True)
        self.use(["voice.onnx"])
        with HubServer({"voice.onnx": BIG}) as server, open(lock, "wb") as held:
            hold(held)
            process = start("model", "stress")
            while "жду" not in process.stderr.readline():  # помощник вышел - пустая строка навсегда
                self.assertIsNone(process.poll())
            (self.blobs / digest(BIG)).write_bytes(BIG)
            held.close()
            finish(process)
            self.assertEqual(server.requests, [])
        self.assertEqual((self.snapshot / "voice.onnx").read_bytes(), BIG)

    def test_progress_without_terminal(self):
        """Агенту и в журнал фонового процесса - строками, не чаще чем на каждые 10%, без \\r."""
        with HubServer({"model.onnx": BIG}) as server:
            answer, errors = ask("fetch", "--url", f"{server.url}/model.onnx", "--to", self.root / "got",
                                 "--sha256", hashlib.sha256(BIG).hexdigest())
        self.assertEqual(answer, {})
        self.assertEqual((self.root / "got").read_bytes(), BIG)
        self.assertEqual(errors.splitlines()[-1], "  3 / 3 МБ")
        self.assertLessEqual(len(errors.splitlines()), 10)
        self.assertNotIn("\r", errors)

    def test_file_without_sum_must_be_whole(self):
        with HubServer({"model.onnx": BIG}, cut=1) as server:
            with self.assertRaises(OSError) as e:
                fetch.file(f"{server.url}/model.onnx", self.root / "got")
        self.assertIn("оборвалась", str(e.exception))

    def test_json(self):
        with HubServer({"answer": '{"версия": [1, 2]}'.encode()}) as server:
            self.assertEqual(fetch.json_from(f"{server.url}/answer", 10), {"версия": [1, 2]})
            with self.assertRaises(OSError) as e:
                fetch.json_from(f"{server.url}/none", 10)
        self.assertIn("404", str(e.exception))

    def test_helper_stops_with_its_owner(self):
        """bormo сняли - загрузка не продолжается без него."""
        with HubServer({"voice.onnx": BIG}, hang=True) as server:
            process = start("fetch", "--url", f"{server.url}/voice.onnx", "--to", self.root / "got")
            deadline = time.time() + 10
            while not server.requests and time.time() < deadline:
                time.sleep(0.05)
            process.stdin.close()
            process.wait(10)
            process.stdout.close()
            process.stderr.close()


def hold(file):
    """Замок так, как его берёт filelock в huggingface_hub."""
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)


@unittest.skipUnless(helper.path(), "нет помощника bormotograf")
class EnvironmentTest(unittest.TestCase):
    """Переменные окружения: где кэш и откуда прокси."""

    def cache(self, **env):
        with mock.patch.dict(os.environ, {"HOME": os.path.abspath("/h"), "USERPROFILE": os.path.abspath("/h"), **env},
                             clear=True):
            return Path(models.listing()["hub"]).as_posix().removeprefix(Path(os.path.abspath("/")).as_posix())

    def test_cache(self):
        self.assertEqual(self.cache(), "h/.cache/huggingface/hub")
        self.assertEqual(self.cache(XDG_CACHE_HOME="x"), "x/huggingface/hub")
        self.assertEqual(self.cache(XDG_CACHE_HOME="x", HF_HOME="y"), "y/hub")
        self.assertEqual(self.cache(HF_HOME="y", HUGGINGFACE_HUB_CACHE="old"), "old")
        self.assertEqual(self.cache(HF_HOME="y", HF_HUB_CACHE="z", HUGGINGFACE_HUB_CACHE="old"), "z")
        self.assertEqual(self.cache(HF_HOME="~/m"), "h/m/hub")
        self.assertEqual(self.cache(HF_HUB_CACHE="$W/x", W="z"), "z/x")

    def test_home_same_in_helper(self):
        """Служебный каталог bormo: Python и помощник ищут его в одном месте."""
        with tempfile.TemporaryDirectory() as tmp:
            for env in ({"XDG_CACHE_HOME": tmp, "LOCALAPPDATA": tmp}, {"HOME": tmp, "USERPROFILE": tmp},
                        {"HOME": tmp, "USERPROFILE": tmp, "XDG_CACHE_HOME": "", "BORMO_MODELS": ""},
                        {"BORMO_MODELS": tmp}):
                with mock.patch.dict(os.environ, env):
                    for name in {"XDG_CACHE_HOME", "LOCALAPPDATA", "BORMO_MODELS"} - set(env):
                        os.environ.pop(name, None)
                    self.assertEqual(Path(models.listing()["home"]), models.home(), env)

    def test_proxy_from_system_settings(self):
        """Прокси, заданный в настройках Windows или macOS, помощник получает переменной."""
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch("urllib.request.getproxies", return_value={"https": "http://p:3128", "ftp": "http://f"}):
            self.assertEqual(fetch._environment(), {"https_proxy": "http://p:3128"})
        with mock.patch.dict(os.environ, {"HTTPS_PROXY": "http://own:1"}, clear=True), \
                mock.patch("urllib.request.getproxies", return_value={"https": "http://p:3128"}):
            self.assertEqual(fetch._environment(), {"HTTPS_PROXY": "http://own:1"})


if __name__ == "__main__":
    unittest.main()
