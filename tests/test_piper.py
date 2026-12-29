"""Голос Piper: обмен с помощником на подменённом процессе и закреплённая версия библиотеки."""

import re
import subprocess
import sys
import textwrap
import tomllib
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from bormotograf.system import native
from bormotograf.voice import piper

ROOT = Path(__file__).resolve().parent.parent
FAKE = textwrap.dedent("""
    import struct, sys
    read, out = sys.stdin.buffer, sys.stdout.buffer
    out.write(b"ready 100\\n"); out.flush()
    while line := read.readline():
        _, speed, size = line.split()
        text = read.read(int(size)).decode()
        if text == "сбой":
            sys.stderr.buffer.write("помощник: кончилась память\\n".encode())
            sys.exit(1)
        if text == "ошибка":
            out.write("error не вышло\\n".encode())
        else:
            out.write(b"audio %d\\n" % len(text) + struct.pack("<f", float(speed)) * len(text))
        out.flush()
""")


class PiperTest(unittest.TestCase):
    def setUp(self):
        self.voice = piper.Piper([sys.executable, "-c", FAKE])
        self.addCleanup(self.voice.close)

    def assert_sound(self, samples, expected):
        np.testing.assert_array_equal(samples, np.array(expected, dtype=np.float32))

    def test_speed_in_request(self):
        self.assertEqual(self.voice.rate, 100)
        self.assert_sound(self.voice("раз", 1.5), [1.5] * 3)
        self.assert_sound(self.voice("да"), [1.0] * 2)
        self.assert_sound(self.voice(""), [])

    def test_refused_phrase(self):
        with self.assertRaises(SystemExit) as stop:
            self.voice("ошибка")
        self.assertEqual(str(stop.exception), "синтез: не вышло")
        self.assert_sound(self.voice("да"), [1.0] * 2)

    def test_crash_names_reason_and_next_phrase_restarts(self):
        with self.assertRaises(SystemExit) as stop:
            self.voice("сбой")
        self.assertEqual(str(stop.exception), "синтез: кончилась память")
        self.assert_sound(self.voice("да"), [1.0] * 2)

    def test_helper_killed_between_phrases(self):
        self.voice.proc.kill()
        self.voice.proc.wait()
        with self.assertRaises(SystemExit):
            self.voice("да")
        self.assert_sound(self.voice("да"), [1.0] * 2)

    def test_closed_helper_exits(self):
        proc = self.voice.proc
        self.voice.close()
        self.assertEqual(proc.returncode, 0)


class LibraryTest(unittest.TestCase):
    def test_pinned_version_is_helper_version(self):
        source = (ROOT / "native/bormotograf/src/voice/sherpa.rs").read_text(encoding="utf-8")
        version = re.search(r'const VERSION: &str = "(.+)"', source)[1]
        pinned = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
        for package in ("sherpa-onnx", "sherpa-onnx-core"):
            self.assertIn(f"{package}=={version}", pinned)

    def test_helper_opens_installed_library(self):
        """Библиотека загружается, версия подходит: помощник доходит до голоса, а голоса нет."""
        wrong = str(Path(__file__))  # не каталог espeak: sherpa-onnx отказывается от голоса сама
        done = subprocess.run([str(native.path()), "synth", "--library", str(piper.library()), "--model", wrong,
                               "--tokens", wrong, "--espeak", wrong], stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=60, check=False)
        self.assertIn("голос не загрузился", done.stderr.decode("utf-8", "replace"))

    def test_no_helper(self):
        with mock.patch.object(native, "path", return_value=None), self.assertRaises(SystemExit) as stop:
            piper.command("dmitri", 1)
        self.assertIn("переустановите", str(stop.exception))


if __name__ == "__main__":
    unittest.main()
