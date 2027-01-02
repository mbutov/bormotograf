"""bormo update программы без Python: архив выпуска, проверка и замена на месте (#237)."""

import functools
import importlib.util
import json
import os
import platform
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

from commandline import clean_environment
from hubserver import HubServer
from test_agents import shared, skill

from bormotograf.core import helper
from tests import standalone

ROOT = Path(__file__).resolve().parents[1]
OLDER, NEWER = "0.22.0", "0.99.0"
TIMEOUT_S = 60
SYSTEM = "macos" if sys.platform == "darwin" else (
    f"{'windows' if sys.platform == 'win32' else 'linux'}-"
    f"{'aarch64' if platform.machine().lower() in ('arm64', 'aarch64') else 'x86_64'}")
# часть имени пакета .whl - конец имени архива
WHEELS = {"manylinux2014_x86_64.manylinux_2_17_x86_64": "linux-x86_64.tar.gz",
          "manylinux2014_aarch64.manylinux_2_17_aarch64": "linux-aarch64.tar.gz",
          "macosx_10_12_universal2.macosx_10_12_x86_64.macosx_11_0_arm64": "macos.tar.gz",
          "win_amd64": "windows-x86_64.zip", "win_arm64": "windows-aarch64.zip"}


def load(name, path):
    """Сценарий path как модуль name."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


archive = load("bormo_archive", ROOT / "native" / "archive.py")


def own_version():
    return subprocess.run([str(helper.required()), "--version"], capture_output=True, encoding="utf-8", check=True,
                          timeout=TIMEOUT_S).stdout.split()[1]


@functools.cache  # программа сжимается секунду
def released(version, program=None):
    """Файлы выпуска version, как их собирает выпуск: путь на сервере - содержимое."""
    with tempfile.TemporaryDirectory() as folder:
        files = archive.contents(program or helper.required().read_bytes(), b"")
        files["skill/SKILL.md"] = skill(version, f"скилл {version}").encode()
        archive.pack(folder, SYSTEM, version, files)
        archive.write_sums(folder)
        return {f"download/{version}/{path.name}": path.read_bytes() for path in Path(folder).iterdir()}


@unittest.skipUnless(helper.path(), "нет помощника bormotograf")
class ArchiveUpdateTest(unittest.TestCase):
    """Новая программа - настоящая, а прежняя - она же, но под другой версией (BORMO_ENTRY)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.fresh = own_version()
        self.program = standalone.unpack(self.home / "программы", has_library=False)
        self.files = {}
        self.server = HubServer(self.files)
        self.server.__enter__()
        self.addCleanup(self.server.__exit__)
        self.releases("0.20.0", OLDER, self.fresh)
        self.env = {**clean_environment(), "HOME": str(self.home), "USERPROFILE": str(self.home),
                    "BORMO_NO_UPDATE_CHECK": "1", "BORMO_MODELS": str(self.home / "models"),
                    "XDG_CONFIG_HOME": str(self.home / "config"), "NO_PROXY": "127.0.0.1",
                    "BORMOTOGRAF_PYPI": self.server.url, "BORMOTOGRAF_RELEASES": self.server.url}
        self.env.pop("CLAUDE_CONFIG_DIR", None)

    def releases(self, *versions):
        self.files["pypi/bormotograf/json"] = json.dumps(
            {"releases": {version: [{"yanked": False}] for version in versions}}).encode()

    def publish(self, version, program=None):
        """Выложить архив версии version: настоящую программу или program."""
        self.files.update(released(version, program))

    def bormo(self, *args, version=None, program=None):
        """Программа, как её запускает пользователь; version - прежняя, этой версии."""
        program = str(program or self.program)
        entry = {"BORMO_ENTRY": json.dumps({"version": version, "program": program})} if version else {}
        return subprocess.run([program, *args], env={**self.env, **entry}, capture_output=True,
                              stdin=subprocess.DEVNULL, encoding="utf-8", timeout=TIMEOUT_S, check=False)

    def file(self):
        """Какой файл лежит на месте программы."""
        return self.program.stat().st_ino

    def left(self):
        """Что лежит в каталоге программы."""
        return sorted(path.name for path in self.program.parent.iterdir())

    def updated(self, *args, version=OLDER, program=None):
        """stdout обновления, которое обязано пройти."""
        before = self.file()
        done = self.bormo("update", *args, version=version, program=program)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f"ставлю bormotograf {self.fresh}", done.stderr)
        self.assertIn(f"готово: bormotograf {self.fresh}", done.stdout)
        self.assertNotIn("не обновлены", done.stderr)
        self.assertNotEqual(self.file(), before)
        self.assertEqual(self.bormo("--version").stdout, f"bormotograf {self.fresh}\n")
        return done.stdout

    def refused(self, *args):
        """Отказ: код 1, прежняя программа на месте."""
        before = self.file()
        done = self.bormo("update", *args, version=OLDER)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertNotIn("готово", done.stdout)
        self.assertEqual((self.file(), self.left()), (before, [self.program.name]))
        return done.stderr

    def skill(self, text):
        """Копия скилла у агента."""
        copy = self.home / shared(".agents")
        copy.parent.mkdir(parents=True)
        copy.write_text(text, encoding="utf-8")
        return copy

    def test_latest_in_place(self):
        self.publish(self.fresh)
        self.updated()
        self.assertTrue(os.access(self.program, os.X_OK))
        self.bormo("voices")  # в Windows прежнюю убирает следующая команда
        self.assertEqual(self.left(), [self.program.name])
        self.assertIn(f"уже установлена bormotograf {self.fresh}", self.bormo("update").stdout)

    def test_running_program_goes_on(self):
        """bormo, который работает в другом окне, обновлению не мешает и сам работает дальше."""
        self.publish(self.fresh)
        window = subprocess.Popen([str(self.program), "mcp"], env=self.env, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8")
        with window:
            self.updated()
            request = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
            window.stdin.write(json.dumps(request) + "\n")
            window.stdin.flush()
            self.assertEqual(json.loads(window.stdout.readline())["id"], 1)
            window.stdin.close()
        self.bormo("voices")
        self.assertEqual(self.left(), [self.program.name])

    @unittest.skipIf(sys.platform == "win32", "ссылки в Windows - с правами")
    def test_through_link(self):
        self.publish(self.fresh)
        link = self.home / "bormo"
        link.symlink_to(self.program)
        self.updated(program=link)
        self.assertTrue(link.is_symlink())

    def test_downgrade_replaces_newer_skill(self):
        self.publish(self.fresh)
        copy = self.skill(skill(NEWER, "новый"))
        self.updated(self.fresh, version=NEWER)
        self.assertIn(f"скилл {self.fresh}", copy.read_text(encoding="utf-8"))

    def test_spoiled_archive(self):
        self.publish(self.fresh)
        (name,) = (name for name in self.files if name.endswith((".gz", ".zip")))
        self.files[name] = self.files[name][:-1] + b"?"
        self.assertIn("сумма", self.refused())

    def test_program_does_not_start(self):
        self.publish(self.fresh, b"not a program")
        self.assertIn("не запустилась", self.refused())

    def test_program_of_other_version(self):
        self.releases(OLDER, NEWER)
        self.publish(NEWER)
        self.assertIn(f"вместо версии {NEWER}", self.refused())

    def test_no_archive(self):
        self.assertIn("у bormotograf 0.20.0 нет готовой программы", self.refused("0.20.0"))
        self.assertIn("404", self.refused())  # выпуск есть, а архивов в нём ещё нет
        self.files[f"download/{self.fresh}/SHA256SUMS"] = b""
        self.assertIn("в SHA256SUMS нет", self.refused())

    def test_package_manager_updates_its_own(self):
        """Программу, поставленную менеджером пакетов, bormo не трогает, а называет его команду."""
        self.releases(OLDER, self.fresh, "0.21.0")
        for folder, command, older in (
                ("Cellar/bormotograf/0.22.0/bin", "brew upgrade bormotograf", "только последнюю версию"),
                ("WinGet/Packages/mbutov.Bormotograf_x/bormotograf-0.22.0", "winget upgrade --id mbutov.Bormotograf",
                 "--version 0.21.0"),
                ("node_modules/@bormotograf/linux-x64", f"npm install -g bormotograf@{self.fresh}",
                 "npm install -g bormotograf@0.21.0")):
            with self.subTest(folder=folder):
                self.program = standalone.unpack(self.home / folder, has_library=False)
                self.assertIn(command, self.refused())
                self.assertIn(older, self.refused("0.21.0"))

    @unittest.skipIf(sys.platform == "win32" or os.geteuid() == 0, "права каталога не мешают")
    def test_folder_is_closed(self):
        self.publish(self.fresh)
        folder = self.program.parent
        folder.chmod(0o555)
        self.addCleanup(folder.chmod, 0o755)
        self.assertIn(str(folder), self.refused())
        self.assertEqual([name for name in self.server.requests if name.startswith("download/")], [])


class ArchiveTest(unittest.TestCase):
    def test_archives_from_wheels(self):
        with tempfile.TemporaryDirectory() as tmp:
            wheels = []
            for tag in WHEELS:
                wheels.append(Path(tmp, f"bormotograf_native-1.2.3-py3-none-{tag}.whl"))
                program = "bormotograf.exe" if tag.startswith("win") else "bormotograf"
                with zipfile.ZipFile(wheels[-1], "w") as wheel:
                    wheel.writestr(f"bormotograf_native/{program}", tag)
                    wheel.writestr("bormotograf_native-1.2.3.dist-info/licenses/THIRD-PARTY-LICENSES.md", "чужие")
            out = Path(tmp, "out")
            subprocess.run([sys.executable, str(ROOT / "native" / "archive.py"), str(out), *map(str, wheels)],
                           check=True, capture_output=True, timeout=TIMEOUT_S)
            names = {f"bormotograf-1.2.3-{end}" for end in WHEELS.values()}
            self.assertEqual({path.name for path in out.iterdir()}, names | {"SHA256SUMS"})
            sums = (out / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
            self.assertEqual({line.split("  ")[1] for line in sums}, names)
            with tarfile.open(out / "bormotograf-1.2.3-macos.tar.gz") as packed:
                modes = {info.name: info.mode for info in packed}
            folder = "bormotograf-1.2.3-macos"
            self.assertEqual(modes, {f"{folder}/bormo": 0o755, f"{folder}/LICENSE": 0o644,
                                     f"{folder}/THIRD-PARTY-LICENSES.md": 0o644, f"{folder}/skill/SKILL.md": 0o644})
            with zipfile.ZipFile(out / "bormotograf-1.2.3-windows-x86_64.zip") as packed:
                self.assertEqual(packed.read("bormotograf-1.2.3-windows-x86_64/bormo.exe"), b"win_amd64")


if __name__ == "__main__":
    unittest.main()
