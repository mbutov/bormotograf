"""Библиотека sherpa-onnx, которой помощник считает модели: закреплённая версия и загрузка.

Обмен с процессом модели, его сбои и зависания - тесты Rust (serve/engine.rs).
"""

import re
import subprocess
import tomllib
import unittest
from pathlib import Path

from bormotograf.core import helper

ROOT = Path(__file__).resolve().parent.parent


class LibraryTest(unittest.TestCase):
    def test_pinned_version_is_helper_version(self):
        source = (ROOT / "native/bormotograf/src/voice/sherpa/mod.rs").read_text(encoding="utf-8")
        version = re.search(r'const VERSION: &str = "(.+)"', source)[1]
        pinned = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
        self.assertIn(f"sherpa-onnx-core=={version}", pinned)

    def test_helper_opens_installed_library(self):
        """Библиотека загружается, версия подходит: помощник доходит до модели, а модели нет."""
        wrong = str(Path(__file__))  # не модель и не каталог espeak
        files = [part for name in ("model", "tokens", "espeak") for part in (f"--{name}", wrong)]
        done = subprocess.run([str(helper.required()), "synth", "--library", str(helper.library()), *files],
                              stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", timeout=60, check=False)
        self.assertEqual(done.returncode, 1)
        self.assertIn("голос не загрузился", done.stderr)


if __name__ == "__main__":
    unittest.main()
