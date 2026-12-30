"""Модели в помощнике: обмен на подменённом процессе и закреплённая версия библиотеки."""

import re
import sys
import textwrap
import tomllib
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from bormotograf.core import helper
from bormotograf.voice import audiofile, engine, stt
from tests.answering import Voice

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


class VoiceTest(unittest.TestCase):
    def setUp(self):
        self.voice = Voice([sys.executable, "-c", FAKE])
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


FILE = textwrap.dedent("""
    import json, sys, time
    read, out = sys.stdin.buffer, sys.stdout.buffer
    def say(line):
        out.write((line + "\\n").encode()); out.flush()
    say("ready 16000")
    while line := read.readline():
        said, name = read.read(int(line.split()[1])).decode().split("\\n")
        if name == "экран.mkv":
            say("unreadable нет звуковой дорожки")
            continue
        say("stage распознавание")
        for k in range(3 if name != "завис.ogg" else 1):
            time.sleep(0.2)
            say(f"part {k * 10} 30.5")
        if name == "завис.ogg":
            read.read()
        say("note файл оборван")
        found = [{"start": 0.5, "end": 1, "text": f"{name} {said}", "track": "mic"}]
        answer = json.dumps({"phrases": found}, ensure_ascii=False).encode()
        say(f"text {len(answer)}")
        out.write(answer); out.flush()
""")


class FileTest(unittest.TestCase):
    """Файл целиком: пока он разбирается, помощник пишет о ходе работы."""

    def setUp(self):
        with (mock.patch.object(engine, "command", return_value=[sys.executable, "-c", FILE]),
              mock.patch.object(stt, "models")):
            self.recognizer = stt.Recognizer()
        self.addCleanup(self.recognizer.engine.close)
        self.report = mock.Mock()

    def file(self, name, said=()):
        return self.recognizer.file(name, self.report, said)

    def test_phrases_and_progress(self):
        """Срок ответа - от последней строки: долгая запись не "зависла"."""
        with mock.patch.object(self.recognizer.engine, "answer_s", 0.5):
            found = self.file("звонок.mkv", [(1.0, 2.5)])
        self.assertEqual(found, [(0.5, 1, 'звонок.mkv {"said": [[1.0, 2.5]]}', "mic")])
        self.assertEqual(self.report.mock_calls, [
            mock.call.stage("распознавание"), mock.call.part(0.0, 30.5), mock.call.part(10.0, 30.5),
            mock.call.part(20.0, 30.5), mock.call.note("файл оборван")])

    def test_hung_after_progress(self):
        with mock.patch.object(self.recognizer.engine, "answer_s", 0.5), self.assertRaises(SystemExit) as stop:
            self.file("завис.ogg")
        self.assertIn("распознавание: модель не ответила", str(stop.exception))
        self.assertEqual(len(self.file("дальше.ogg")), 1)

    def test_unreadable_file_keeps_model(self):
        proc = self.recognizer.engine.proc
        with self.assertRaises(audiofile.Unreadable) as failure:
            self.file("экран.mkv")
        self.assertEqual(str(failure.exception), "нет звуковой дорожки")
        self.assertEqual(len(self.file("дальше.ogg")), 1)
        self.assertIs(self.recognizer.engine.proc, proc)

    def test_interrupted_by_user(self):
        """Ctrl+C посреди записи: помощник её не доделывает."""
        proc = self.recognizer.engine.proc
        self.report.part.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.file("звонок.mkv")
        self.assertIsNotNone(proc.returncode)
        self.report.part.side_effect = None
        self.assertEqual(len(self.file("дальше.ogg")), 1)


class LibraryTest(unittest.TestCase):
    def test_pinned_version_is_helper_version(self):
        source = (ROOT / "native/bormotograf/src/voice/sherpa/mod.rs").read_text(encoding="utf-8")
        version = re.search(r'const VERSION: &str = "(.+)"', source)[1]
        pinned = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
        self.assertIn(f"sherpa-onnx-core=={version}", pinned)

    def test_helper_opens_installed_library(self):
        """Библиотека загружается, версия подходит: помощник доходит до модели, а модели нет."""
        wrong = str(Path(__file__))  # не модель и не каталог espeak
        cmd = engine.command("synth", "", lambda: {"model": wrong, "tokens": wrong, "espeak": wrong})
        with self.assertRaises(SystemExit) as stop:
            engine.Engine(cmd, "синтез", 0)
        self.assertIn("голос не загрузился", str(stop.exception))

    def test_no_helper(self):
        with mock.patch.object(helper, "path", return_value=None), self.assertRaises(SystemExit) as stop:
            engine.command("synth", "", dict)
        self.assertIn("переустановите", str(stop.exception))


if __name__ == "__main__":
    unittest.main()
