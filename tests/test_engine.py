"""Модели в помощнике: обмен на подменённом процессе и закреплённая версия библиотеки."""

import re
import sys
import textwrap
import time
import tomllib
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from bormotograf.core import helper
from bormotograf.voice import engine, stt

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
        if text == "зависла":
            sys.stdin.read()
        if text == "ошибка":
            out.write("error не вышло\\n".encode())
        else:
            out.write(b"audio %d\\n" % len(text) + struct.pack("<f", float(speed)) * len(text))
        out.flush()
""")


class PiperTest(unittest.TestCase):
    def setUp(self):
        self.voice = engine.Voice([sys.executable, "-c", FAKE])
        self.addCleanup(self.voice.engine.close)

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
        self.voice.engine.proc.kill()
        self.voice.engine.proc.wait()
        self.assert_sound(self.voice("да"), [1.0] * 2)

    def test_killed_on_phrase_is_told(self):
        self.assertIn("не хватило памяти", helper.error("помощник: старое\n".encode(), helper.KILLED))

    def test_hung_helper_stopped_and_next_phrase_restarts(self):
        """Модель зависла: ошибка у одной фразы, очередь не стоит (#264)."""
        with (mock.patch.object(self.voice.engine, "answer_s", 0.3), mock.patch.object(self.voice.engine, "byte_s", 0),
              self.assertRaises(SystemExit) as stop):
            self.voice("зависла")
        self.assertIn("синтез: модель не ответила за", str(stop.exception))
        self.assert_sound(self.voice("да"), [1.0] * 2)

    def test_closed_helper_exits(self):
        proc = self.voice.engine.proc
        self.voice.engine.close()
        self.assertEqual(proc.returncode, 0)


HEARD = textwrap.dedent("""
    import sys
    read, out = sys.stdin.buffer, sys.stdout.buffer
    out.write(b"ready 16000\\n"); out.flush()
    while line := read.readline():
        count = int(line.split()[1])
        read.read(count * 4)
        text = f"слышно {count}".encode() if count else b""
        out.write(b"text %d\\n" % len(text) + text); out.flush()
""")


class RecognizerTest(unittest.TestCase):
    def test_words_of_phrase(self):
        with (mock.patch.object(engine, "command", return_value=[sys.executable, "-c", HEARD]),
              mock.patch.object(stt, "models")):
            recognize = stt.Recognizer()
        self.addCleanup(recognize.engine.close)
        self.assertEqual(recognize(np.zeros(5, dtype=np.float64)), "слышно 5")
        self.assertEqual(recognize(np.zeros(0, dtype=np.float32)), "")


class SplitTest(unittest.TestCase):
    """Запись - в stdin помощника целиком, куски речи - по одному."""

    def split(self, script, audio):
        with (mock.patch.object(engine, "command", return_value=[sys.executable, "-c", script]),
              mock.patch.object(stt, "models")):
            yield from stt.split(audio)

    def test_pieces_of_recording(self):
        audio = np.arange(1, 16001, dtype=np.float32)
        script = "import sys; n = len(sys.stdin.buffer.read()) // 4; print(0, 3); print(n - 2, 4)"
        (first, sound), (last, tail) = self.split(script, audio)
        self.assertEqual((first, last), (0, 15998 / 16000))
        np.testing.assert_array_equal(sound, [1, 2, 3])
        np.testing.assert_array_equal(tail, [15999, 16000, 0, 0])  # дополнено тишиной

    def test_reader_stopped_early(self):
        """Распознавание упало посреди записи: помощник не остаётся работать."""
        script = "import time; print(0, 1, flush=True); time.sleep(60)"
        pieces = self.split(script, np.zeros(1 << 20, dtype=np.float32))
        next(pieces)
        started = time.monotonic()
        pieces.close()  # ждёт выхода помощника
        self.assertLess(time.monotonic() - started, 30)

    def test_failure_names_reason(self):
        script = "import sys; sys.stderr.buffer.write('помощник: нет модели\\n'.encode()); sys.exit(1)"
        with self.assertRaises(SystemExit) as stop:
            list(self.split(script, np.zeros(1 << 20, dtype=np.float32)))
        self.assertEqual(str(stop.exception), "детектор речи: нет модели")


class LibraryTest(unittest.TestCase):
    def test_pinned_version_is_helper_version(self):
        source = (ROOT / "native/bormotograf/src/voice/sherpa/mod.rs").read_text(encoding="utf-8")
        version = re.search(r'const VERSION: &str = "(.+)"', source)[1]
        pinned = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
        self.assertIn(f"sherpa-onnx-core=={version}", pinned)

    def test_helper_opens_installed_library(self):
        """Библиотека загружается, версия подходит: помощник доходит до модели, а модели нет."""
        wrong = str(Path(__file__))  # не модель и не каталог espeak
        cmd = engine.command("synth", model=wrong, tokens=wrong, espeak=wrong)
        with self.assertRaises(SystemExit) as stop:
            engine.Engine(cmd, "синтез", 0)
        self.assertIn("голос не загрузился", str(stop.exception))

    def test_no_helper(self):
        with mock.patch.object(helper, "path", return_value=None), self.assertRaises(SystemExit) as stop:
            engine.command("synth")
        self.assertIn("переустановите", str(stop.exception))


if __name__ == "__main__":
    unittest.main()
