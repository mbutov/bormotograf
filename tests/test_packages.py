"""Пакеты brew, winget и npm из архивов выпуска (#237)."""

import functools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from commandline import clean_environment
from test_archive import WHEELS, archive, load, own_version

from bormotograf.core import helper

ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.2.3"
TIMEOUT_S = 60
SYSTEMS = [name.split(".")[0] for name in WHEELS.values()]
NODE = shutil.which("node")
IS_WINDOWS = sys.platform == "win32"

packages = load("bormo_packages", ROOT / "packaging" / "packages.py")


def built(folder, version=VERSION, systems=SYSTEMS, program=b"program"):
    """Пакеты из архивов с программой program; каталог с ними."""
    archives = Path(folder, "archives")
    archives.mkdir()
    for system in systems:
        archive.pack(archives, system, version, archive.contents(program + system.encode(), b"licenses"))
    archive.write_sums(archives)
    target = Path(folder, "packages")
    packages.main(archives, target)
    return target


class PackagesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.target = built(tmp.name)
        sums = Path(tmp.name, "archives", "SHA256SUMS").read_text(encoding="utf-8").splitlines()
        cls.sums = {name: digest for digest, name in (line.split("  ") for line in sums)}

    def read(self, name):
        return (self.target / name).read_text(encoding="utf-8")

    def test_formula(self):
        formula = self.read("brew/bormotograf.rb")
        self.assertIn(f'  version "{VERSION}"\n', formula)
        for name, digest in self.sums.items():
            if "windows" in name:
                self.assertNotIn(name, formula)
                continue
            address = f'releases/download/{VERSION}/{name}"\n      sha256 "{digest}"'
            self.assertEqual(formula.count(address), 2 if "macos" in name else 1, name)

    def test_winget(self):
        names = {path.name for path in (self.target / "winget").iterdir()}
        self.assertEqual(names, {f"mbutov.Bormotograf{kind}.yaml" for kind in (
            "", ".installer", ".locale.en-US", ".locale.ru-RU")})
        for name in names:
            self.assertIn(f"PackageVersion: {VERSION}\n", self.read(f"winget/{name}"))
        installer = self.read("winget/mbutov.Bormotograf.installer.yaml")
        for machine, system in (("x64", "windows-x86_64"), ("arm64", "windows-aarch64")):
            name = f"bormotograf-{VERSION}-{system}"
            self.assertIn(f"- Architecture: {machine}\n", installer)
            self.assertIn(f"InstallerSha256: {self.sums[name + '.zip'].upper()}\n", installer)
            self.assertIn(f"RelativeFilePath: {name}\\bormo.exe\n", installer)

    def test_npm(self):
        main = json.loads(self.read("npm/bormotograf/package.json"))
        folders = {path.name for path in (self.target / "npm").iterdir()} - {"bormotograf"}
        self.assertEqual(main["optionalDependencies"], {f"@bormotograf/{name}": VERSION for name in folders})
        launcher = self.read("npm/bormotograf/bin/bormo.js")
        for name in folders:
            with self.subTest(name=name):
                about = json.loads(self.read(f"npm/{name}/package.json"))
                self.assertEqual((about["name"], about["version"]), (f"@bormotograf/{name}", VERSION))
                self.assertIn(f'"{name}"', launcher)
                program = self.target / "npm" / name / ("bormo.exe" if "win32" in name else "bormo")
                self.assertTrue(program.read_bytes().startswith(b"program"))
                self.assertTrue(IS_WINDOWS or os.access(program, os.X_OK))
                self.assertTrue((program.parent / "THIRD-PARTY-LICENSES.md").is_file())

    def test_all_systems_are_needed(self):
        with tempfile.TemporaryDirectory() as folder, self.assertRaisesRegex(SystemExit, "macos"):
            built(folder, systems=[system for system in SYSTEMS if system != "macos"])


@functools.cache
def npm_name():
    return subprocess.run([NODE, "-p", "process.platform === 'darwin' ? 'darwin' : process.platform + '-' + process.arch"],
                          capture_output=True, encoding="utf-8", check=True, timeout=TIMEOUT_S).stdout.strip()


@unittest.skipUnless(NODE and helper.path(), "нет Node.js или помощника bormotograf")
class LauncherTest(unittest.TestCase):
    """Команда bormo из npm: пакеты разложены, как их кладёт npm install."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        target = built(self.home, own_version())
        modules = self.home / "node_modules"
        shutil.copytree(target / "npm" / "bormotograf", modules / "bormotograf")
        self.own = modules / "@bormotograf" / npm_name()
        shutil.copytree(target / "npm" / npm_name(), self.own)
        self.program = self.own / ("bormo.exe" if IS_WINDOWS else "bormo")
        shutil.copy2(helper.required(), self.program)
        self.line = [NODE, str(modules / "bormotograf" / "bin" / "bormo.js")]
        self.env = {**clean_environment(), "HOME": str(self.home), "USERPROFILE": str(self.home),
                    "BORMO_NO_UPDATE_CHECK": "1", "BORMO_MODELS": str(self.home / "models")}

    def bormo(self, *args):
        return subprocess.run([*self.line, *args], env=self.env, capture_output=True, stdin=subprocess.DEVNULL,
                              encoding="utf-8", timeout=TIMEOUT_S, check=False)

    def test_output_and_code(self):
        self.assertEqual(self.bormo("--version").stdout, f"bormotograf {own_version()}\n")
        wrong = self.bormo("нет такой")
        self.assertEqual(wrong.returncode, 2)
        self.assertIn("нет такой команды", wrong.stderr)

    def test_no_program(self):
        shutil.rmtree(self.own)
        done = self.bormo("--version")
        self.assertEqual(done.returncode, 1)
        self.assertIn(f"нет пакета @bormotograf/{npm_name()}", done.stderr)

    def server(self):
        """bormo mcp: работает, пока открыт stdin."""
        process = subprocess.Popen([*self.line, "mcp"], env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, encoding="utf-8")
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.stdin.close)
        request = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
        process.stdin.write(json.dumps(request) + "\n")
        process.stdin.flush()
        self.assertEqual(json.loads(process.stdout.readline())["id"], 1)
        return process

    def test_program_ends_with_launcher(self):
        """Остановили запускатель - программа не остаётся: её stdout закрывается."""
        process = self.server()
        process.terminate()
        code = process.wait(TIMEOUT_S)
        self.assertEqual(process.stdout.read(), "")
        if not IS_WINDOWS:
            self.assertEqual(code, 0)  # так на TERM выходит и сама программа


if __name__ == "__main__":
    unittest.main()
