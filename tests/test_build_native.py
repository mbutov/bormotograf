"""Сборка пакета помощника (#119): исполняемый файл переезжает из каталога команд в пакет."""

import base64
import hashlib
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

SPEC = importlib.util.spec_from_file_location("build_native", Path(__file__).parent.parent / "native" / "build_native.py")
build_native = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build_native)

DIST = "bormotograf_native-0.11.0"


def wheel(folder, exe="bormotograf"):
    """Пакет, как его собирает maturin с bindings = "bin"."""
    path = Path(folder) / f"{DIST}-py3-none-linux_x86_64.whl"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("bormotograf_native/__init__.py", "EXECUTABLE = None\n")
        info = zipfile.ZipInfo(f"{DIST}.data/scripts/{exe}")
        info.external_attr = 0o755 << 16
        z.writestr(info, b"\x7fELF helper")
        z.writestr(f"{DIST}.dist-info/METADATA", "Name: bormotograf-native\n")
        z.writestr(f"{DIST}.dist-info/RECORD", "stale\n")
    return path


class RelocateTest(unittest.TestCase):
    def check(self, exe):
        with tempfile.TemporaryDirectory() as tmp:
            path = wheel(tmp, exe)
            self.assertTrue(build_native.relocate(path))
            with zipfile.ZipFile(path) as z:
                names = z.namelist()
                self.assertIn(f"bormotograf_native/{exe}", names)
                self.assertFalse(any(".data/" in n for n in names), names)
                self.assertEqual(z.read(f"bormotograf_native/{exe}"), b"\x7fELF helper")
                self.assertEqual(z.getinfo(f"bormotograf_native/{exe}").external_attr >> 16 & 0o111, 0o111)
                record = z.read(f"{DIST}.dist-info/RECORD").decode().splitlines()
                rows = {line.split(",")[0]: line.split(",")[1:] for line in record}
                self.assertEqual(sorted(rows), sorted(names))
                for name in names:
                    if name.endswith("RECORD"):
                        self.assertEqual(rows[name], ["", ""])
                        continue
                    data = z.read(name)
                    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
                    self.assertEqual(rows[name], [f"sha256={digest}", str(len(data))], name)
            self.assertFalse(build_native.relocate(path))  # второй раз - уже в пакете

    def test_posix(self):
        self.check("bormotograf")

    def test_windows(self):
        self.check("bormotograf.exe")

    def test_command_in_windows_console(self):
        """Как в выпуске (release.yml): команда в консоли cp1252 раннера Windows."""
        with tempfile.TemporaryDirectory() as tmp:
            path = wheel(tmp)
            result = subprocess.run([sys.executable, SPEC.origin, str(path)], capture_output=True, check=False,
                                    env={**os.environ, "PYTHONIOENCODING": "cp1252"})
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
            with zipfile.ZipFile(path) as z:
                self.assertIn("bormotograf_native/bormotograf", z.namelist())

    def test_no_helper(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / f"{DIST}-py3-none-any.whl"
            with zipfile.ZipFile(path, "w") as z:
                z.writestr(f"{DIST}.dist-info/RECORD", "")
            with self.assertRaises(SystemExit):
                build_native.relocate(path)


if __name__ == "__main__":
    unittest.main()
