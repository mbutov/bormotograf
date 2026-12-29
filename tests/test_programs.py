"""Программы и модули берутся из установленных, а не из текущего каталога."""

import contextlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from bormotograf.core import programs

WINDOWS = sys.platform == "win32"
PLANTED = "raise SystemExit('исполнен файл из текущего каталога')"


class ProgramsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()

    def test_module_from_current_folder_not_used(self):
        for name in ("queue.py", "json.py", "socket.py"):
            (self.folder / name).write_text(PLANTED, encoding="utf-8")
        env = {**os.environ, "BORMO_NO_UPDATE_CHECK": "1", "PYTHONUTF8": "1"}
        done = subprocess.run(programs.python("bormotograf.cli", "--version"), cwd=self.folder, env=env,
                              capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_program_from_current_folder_not_found(self):
        name = "bormo-planted"
        planted = self.folder / (f"{name}.exe" if WINDOWS else name)
        planted.write_bytes(b"")
        planted.chmod(0o755)
        with contextlib.chdir(self.folder):
            self.assertIsNone(programs.which(name))
            self.assertNotEqual(Path(programs.path(name)).parent, self.folder)

    @unittest.skipUnless(WINDOWS, "в Windows программу без полного пути ищут и в текущем каталоге")
    def test_full_path_on_windows(self):
        for name in ("taskkill", "powershell"):
            with self.subTest(name):
                self.assertTrue(Path(programs.path(name)).is_file())
        self.assertTrue(Path(programs.path("нет-такой-программы")).is_absolute())


if __name__ == "__main__":
    unittest.main()
