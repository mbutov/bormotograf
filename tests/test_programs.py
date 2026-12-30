"""Модули берутся из установленных, а не из текущего каталога."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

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
        done = subprocess.run([sys.executable, "-P", "-m", "bormotograf.cli", "--version"], cwd=self.folder, env=env,
                              capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == "__main__":
    unittest.main()
