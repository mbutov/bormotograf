"""bormo без Python: одна программа с библиотекой рядом (#237)."""

import io
import json
import os
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest
import zipfile
from pathlib import Path

from commandline import clean_environment

from bormotograf.core import helper
from tests import fakemodels, hubserver, standalone
from tests.bormo import Bormo

SKILL = Path(__file__).resolve().parents[1] / "skills" / "bormo" / "SKILL.md"
TIMEOUT_S = 60
# загрузка, которую повторяют, сдаётся после пауз в 1, 2, 4 и 8 секунд
RETRIES_S = 15
SYSTEMS = [f"{system}-{machine}" for system in ("linux", "macos", "windows") for machine in ("x86_64", "aarch64")]


@unittest.skipUnless(helper.path() and helper.library(), "нет помощника bormotograf или sherpa-onnx-core")
class StandaloneTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.program = standalone.unpack(Path(tmp.name, "архив bormo"))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.env = {**clean_environment(), "HOME": tmp.name, "USERPROFILE": tmp.name, "BORMO_NO_UPDATE_CHECK": "1",
                    "BORMO_MODELS": str(self.home / "models"), "XDG_CONFIG_HOME": str(self.home / "config")}
        self.env.pop("CLAUDE_CONFIG_DIR", None)

    def run_program(self, *args, program=None, **env):
        return subprocess.run([str(program or self.program), *args], env={**self.env, **env}, capture_output=True,
                              stdin=subprocess.DEVNULL, encoding="utf-8", timeout=TIMEOUT_S, check=False)

    def ok(self, *args, **more):
        done = self.run_program(*args, **more)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def refused(self, *args, **more):
        done = self.run_program(*args, **more)
        self.assertEqual((done.returncode, done.stdout), (1, ""), done.stderr)
        return done.stderr

    def test_version_is_own(self):
        native = subprocess.run([str(helper.required()), "--version"], capture_output=True, encoding="utf-8",
                                timeout=TIMEOUT_S, check=True).stdout.split()[1]
        self.assertEqual(self.ok("--version"), f"bormotograf {native}\n")

    def test_helper_commands_after_mark(self):
        """`devices` пользователя и `devices` помощника - разные команды одной программы."""
        self.assertTrue(self.ok("--helper", "--version").startswith("bormotograf-native "))
        self.assertEqual(self.run_program("serve", "--version").returncode, 2)

    def test_folder_stays_clean(self):
        """Страницу руководства распакованная программа рядом с собой не кладёт."""
        self.ok("voices")
        self.assertEqual({path.name for path in self.program.parent.iterdir()}, {self.program.name, "lib"})
        self.assertFalse((self.program.parent.parent / "share").exists())

    def test_library_is_downloaded(self):
        """Рядом с программой библиотеки нет - один раз скачана; подменённая не распаковывается."""
        bare = standalone.unpack(self.home / "bare", has_library=False)
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w") as package:
            for file in helper.library().parent.iterdir():
                package.write(file, f"sherpa_onnx/lib/{file.name}")
        name = "sherpa_onnx_core-1.0-py3-none-any.whl"
        with hubserver.HubServer({name: packed.getvalue()}) as server:
            library = {system: hubserver.web(server.url, name, packed.getvalue()) for system in SYSTEMS}
            catalog = hubserver.catalog(self.home / "catalog.json", library=library)
            # без фонового процесса: его пришлось бы останавливать
            env = {**catalog, **fakemodels.env(), "NO_PROXY": "127.0.0.1", "BORMO_NO_SERVER": "1"}
            say = ("say", "-o", str(self.home / "a.wav"), "привет")
            server.broken = True
            self.assertIn("сумма", self.refused(*say, program=bare, **env))
            self.assertFalse((self.home / "a.wav").exists())
            server.broken = False
            self.ok(*say, program=bare, **env)
            count = len(server.requests)
            self.ok(*say, program=bare, **env)
            self.assertEqual(len(server.requests), count)
        self.assertGreater((self.home / "a.wav").stat().st_size, 1000)
        found = {path.name for path in (self.home / "models" / name.removesuffix(".whl")).iterdir()}
        self.assertIn(helper.library().name, found)

    @unittest.skipUnless(sys.platform == "linux", "корневые сертификаты отдельным пакетом - только в Linux")
    def test_missing_certificates_are_named(self):
        """Без корневых сертификатов загрузка не повторяется, а ошибка называет пакет (#288)."""
        bare = standalone.unpack(self.home / "bare", has_library=False)
        name = "sherpa_onnx_core-1.0-py3-none-any.whl"
        with hubserver.HubServer({name: b""}) as server:
            url = server.url.replace("http://", "https://")
            library = {system: hubserver.web(url, name, b"") for system in SYSTEMS}
            catalog = hubserver.catalog(self.home / "catalog.json", library=library)
            env = {**catalog, **fakemodels.env(), "NO_PROXY": "127.0.0.1", "BORMO_NO_SERVER": "1",
                   "SSL_CERT_FILE": os.devnull, "SSL_CERT_DIR": str(self.home / "нет")}
            started = time.monotonic()
            error = self.refused("say", "-o", str(self.home / "a.wav"), "привет", program=bare, **env)
        self.assertIn("ca-certificates", error)
        self.assertLess(time.monotonic() - started, RETRIES_S)

    def test_library_is_the_locked_one(self):
        """Программа скачивает те же пакеты, что закреплены для установки с Python."""
        root = SKILL.parents[2]
        catalog = json.loads((root / "native/bormotograf/src/models/catalog.json").read_text(encoding="utf-8"))
        lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
        core = next(package for package in lock["package"] if package["name"] == "sherpa-onnx-core")
        locked = {wheel["url"]: wheel["hash"] for wheel in core["wheels"]}
        self.assertEqual(set(catalog["library"]), set(SYSTEMS))
        for system, package in catalog["library"].items():
            with self.subTest(system=system):
                self.assertEqual(locked.get(package["url"]), f"sha256:{package['sha256']}")
                self.assertEqual(package["name"], package["url"].rsplit("/", 1)[1])

    def test_skill_is_inside(self):
        (self.home / ".claude").mkdir()
        self.ok("agents", "--install-skill")
        copy = self.home / ".claude" / "skills" / "bormo" / "SKILL.md"
        self.assertEqual(copy.read_bytes(), SKILL.read_bytes())

    def test_silero_needs_python(self):
        for args in (["-o", str(self.home / "a.wav")], ["--dry-run"]):
            with self.subTest(args=args):
                problem = self.refused("say", "--engine", "silero", *args, "привет")
                self.assertIn("голоса Silero говорят только в bormo, поставленном с Python", problem)

    def test_report_names_installation(self):
        report = self.home / "report.md"
        self.ok("report", "-o", str(report))
        self.assertIn("установка: программа без Python", report.read_text(encoding="utf-8"))

    def test_daemon_from_itself(self):
        """Фоновый процесс программа запускает из себя же, и через ссылку тоже."""
        bormo = Bormo(self, command=[str(self.program)])
        written = bormo.tmp / "ответ.wav"
        bormo.ok("say", "-o", str(written), "привет")
        self.assertGreater(written.stat().st_size, 1000)
        status = bormo.ok("serve", "--status")
        self.assertIn("фоновый процесс", status)
        if sys.platform != "win32":
            link = bormo.tmp / "bormo"
            os.symlink(self.program, link)
            linked = Bormo(self, command=[str(link)])
            linked.ok("say", "-o", str(written), "ещё раз")


if __name__ == "__main__":
    unittest.main()
