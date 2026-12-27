"""Команда bormo снаружи, как её видит пользователь: запуск и сравнение вывода с эталоном.

Не импортирует bormotograf: проверяет любую сборку команды. По умолчанию -
bormo рядом с этим Python (окружение разработки), другую сборку задаёт
BORMO_BIN - путь к исполняемому файлу. Эталоны - tests/golden/ (golden.py).

Файлы звука (AudioFilesTest, спецификация audio-files, #232) - на эталонах
tests/golden/audio/; сценарии с распознаванием и синтезом идут, только если
задана BORMO_BLACKBOX_MODELS=1: bormo с уже скачанными моделями, окружение - как
у пользователя (BORMO_MODELS, HOME не подменяются).

Команды и ключи, переменные из справки и инструменты MCP - то, что обещает
совместимость с 1.0 (docs/index.md): пропавшее из эталона - несовместимое
изменение. Добавленное в bormo вписать в эталон:
BORMO_GOLDEN_UPDATE=1 python -m unittest test_blackbox (из tests/), затем
просмотреть git diff.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import golden

PARALLEL = 4
TIMEOUT_S = 60
AUDIO = golden.FOLDER / "audio"
PHRASE_A = "Сегодня хорошая погода, пойдём гулять в парк."
PHRASE_B = "Завтра утром мы поедем на дачу."
MAX_LETTER_MISMATCH = 0.1  # распознавание и так слегка зависит от кодека
TRANSCRIBE_TIMEOUT_S = 300
PHRASE_FILES = ("voice.ogg", "vorbis.ogg", "aac-lc.m4a", "he-aac.m4a", "he-aac-v2.m4a", "phrase.mp3",
                "mono-16k.wav", "stereo-44k.wav", "phone-8k.wav", "phrase.flac", "phrase.webm", "video.mp4",
                "video.mkv", "voice-named.mp3")
SAY_SUFFIXES = {".wav": "pcm_s16le", ".ogg": "opus", ".opus": "opus", ".mp3": "mp3", ".m4a": "aac",
                ".WAV": "pcm_s16le"}
OPTION_LINE = re.compile(r"^  +(-[^ ].*)$")
OPTION = re.compile(r"(?<![\w-])(--?[A-Za-z][\w-]*)(?: \{([^}]*)\})?")
ENV = re.compile(r"\b(BORMO_[A-Z_]+|HF_ENDPOINT)\b")
MCP_LIST = [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                        "clientInfo": {"name": "test", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]


def bormo_command():
    """Команда bormo под проверкой: BORMO_BIN или bormo окружения этого Python."""
    if os.environ.get("BORMO_BIN"):
        return [os.environ["BORMO_BIN"]]
    return [str(Path(sys.executable).with_name("bormo.exe" if sys.platform == "win32" else "bormo"))]


class BlackboxTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env = {**os.environ, "BORMO_MODELS": tmp.name, "BORMO_NO_UPDATE_CHECK": "1",
                    "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}

    def bormo(self, *args, stdin=None):
        """stdout команды; ненулевой код - провал теста с её stderr."""
        done = subprocess.run([*bormo_command(), *args], input=stdin, capture_output=True, text=True,
                              encoding="utf-8", env=self.env, timeout=TIMEOUT_S, check=False)
        self.assertEqual(done.returncode, 0, f"bormo {' '.join(args)}: {done.stderr}")
        return done.stdout

    def test_say_dry_run(self):
        """Чтение текста: say --dry-run на эталоне tests/golden/say-dry-run.jsonl."""
        cases = golden.cases("say-dry-run")
        with ThreadPoolExecutor(PARALLEL) as pool:
            spoken = list(pool.map(lambda case: self.bormo("say", "--dry-run", case["text"]).strip(), cases))
        for case, got in zip(cases, spoken):
            with self.subTest(text=case["text"]):
                self.assertEqual(got, case["spoken"])

    def test_say_dry_run_stress_by_engine(self):
        """Ударение в тексте (#242): Silero получает плюс перед гласной, Piper - слово без знаков."""
        text = "Это втор+ой за\u0301мок, 2+2 и C++."
        silero = self.bormo("say", "--dry-run", "--engine", "silero", text)
        # с поставленным Silero RUAccent добавит ударения и в остальные слова (#240)
        for part in ("втор+ой з+амок,", "два плюс два", "си++."):
            self.assertIn(part, silero)
        self.assertNotIn("\u0301", silero)
        self.assertEqual(self.bormo("say", "--dry-run", text).strip(), "Это второй замок, два плюс два и си++.")

    def test_commands_and_options(self):
        """Команды, их ключи и значения ключей из справки."""
        top = self.bormo("--help")
        commands = re.findall(r"^    ([a-z]+) {2,}", top, re.M)
        found = {command: options_of(self.bormo(command, "--help")) for command in commands}
        self.assert_golden("cli", found)

    def test_environment(self):
        """Переменные окружения из bormo --help."""
        self.assert_golden("environment", sorted(set(ENV.findall(self.bormo("--help")))))

    def test_mcp_tools(self):
        """Инструменты MCP-сервера и их параметры: имена, обязательные, допустимые значения."""
        out = self.bormo("mcp", stdin="".join(json.dumps(message) + "\n" for message in MCP_LIST))
        reply = next(json.loads(line) for line in out.splitlines() if '"id": 2' in line or '"id":2' in line)
        tools = {}
        for tool in reply["result"]["tools"]:
            schema = tool["inputSchema"]
            tools[tool["name"]] = {name: {"required": name in schema.get("required", []),
                                          **({"enum": spec["enum"]} if "enum" in spec else {})}
                                   for name, spec in sorted(schema.get("properties", {}).items())}
        self.assert_golden("mcp", tools)

    def assert_golden(self, name, found):
        """Сверка с tests/golden/<name>.json: пропавшее - несовместимо, новое - вписать в эталон."""
        path = golden.FOLDER / f"{name}.json"
        if os.environ.get("BORMO_GOLDEN_UPDATE"):
            path.write_text(json.dumps(found, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        expected = json.loads(path.read_text(encoding="utf-8"))
        missing, added = difference(expected, found), difference(found, expected)
        self.assertFalse(missing, f"пропало из bormo (несовместимо с обещанием 1.0): {missing}")
        self.assertFalse(added, f"новое в bormo - вписать в эталон {path.name} (BORMO_GOLDEN_UPDATE=1): {added}")


class AudioFilesTest(unittest.TestCase):
    """Файлы звука: чтение transcribe и запись say -o (спецификация audio-files, #232)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.env = {**os.environ, "BORMO_NO_UPDATE_CHECK": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}

    def run_bormo(self, *args):
        return subprocess.run([*bormo_command(), *args], capture_output=True, text=True, encoding="utf-8",
                              env=self.env, timeout=TRANSCRIBE_TIMEOUT_S, check=False)

    def transcribe(self, *args):
        """Строки расшифровки; ненулевой код - провал теста."""
        done = self.run_bormo("transcribe", *args)
        self.assertEqual(done.returncode, 0, f"transcribe {' '.join(args)}: {done.stderr}")
        return [line for line in done.stdout.splitlines() if line.strip()]

    def assert_phrase(self, text, phrase, where):
        self.assertLessEqual(letter_mismatch(text, phrase), MAX_LETTER_MISMATCH, f"{where}: {text!r}")

    def test_say_unknown_extension(self):
        target = self.tmp / "ответ.flac"
        done = self.run_bormo("say", "-o", str(target), "текст")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(".ogg", done.stderr)
        self.assertFalse(target.exists())

    def test_say_missing_folder(self):
        done = self.run_bormo("say", "-o", str(self.tmp / "нет" / "ответ.ogg"), "текст")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("нет", done.stderr)


@unittest.skipUnless(os.environ.get("BORMO_BLACKBOX_MODELS"), "нужны модели bormo: BORMO_BLACKBOX_MODELS=1")
class AudioFilesWithModelsTest(AudioFilesTest):
    """Сценарии с распознаванием и синтезом: модели - уже скачанные у bormo."""

    def test_formats(self):
        for name in PHRASE_FILES:
            with self.subTest(name):
                self.assert_phrase(" ".join(self.transcribe("--plain", str(AUDIO / name))), PHRASE_A, name)

    def test_timestamps_after_silence(self):
        for name in ("long.ogg", "long.m4a", "long.mp3"):
            with self.subTest(name):
                lines = self.transcribe(str(AUDIO / name))
                self.assertTrue(lines, name)
                self.assertRegex(lines[0], r"^\[00:00:(49|50)\] ", name)

    def test_call_tracks(self):
        lines = self.transcribe(str(AUDIO / "call.mka"))
        self.assertEqual([line.split("] ", 1)[1].split(":", 1)[0] for line in lines], ["я", "собеседник"])
        self.assert_phrase(lines[0].split(": ", 1)[1], PHRASE_A, "микрофон")
        self.assert_phrase(lines[1].split(": ", 1)[1], PHRASE_B, "собеседники")

    def test_unnamed_tracks_mixed(self):
        lines = self.transcribe("--plain", str(AUDIO / "two-tracks.mka"))
        self.assertEqual(len(lines), 2, lines)
        self.assert_phrase(lines[0], PHRASE_A, "первая дорожка")
        self.assert_phrase(lines[1], PHRASE_B, "вторая дорожка")

    def test_mix_track_only(self):
        lines = self.transcribe("--plain", str(AUDIO / "mix-and-other.mka"))
        self.assertEqual(len(lines), 1, lines)
        self.assert_phrase(lines[0], PHRASE_A, "вместе")

    def test_unfinished_and_cut(self):
        for name in ("unfinished.mka", "cut.mp3", "cut.ogg"):
            with self.subTest(name):
                self.assertTrue(self.transcribe(str(AUDIO / name)), name)

    def test_no_audio_track(self):
        done = self.run_bormo("transcribe", str(AUDIO / "screen.mkv"))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("screen.mkv", done.stderr)
        self.assertIn("нет звуковой дорожки", done.stderr)

    def test_not_audio(self):
        done = self.run_bormo("transcribe", str(AUDIO / "notes.txt"))
        self.assertNotEqual(done.returncode, 0)
        # текст сообщения не обещан: 0.19.0 через фоновый процесс писал ошибку ffmpeg
        self.assertIn("notes.txt", done.stderr)
        self.assertNotIn("Traceback", done.stderr)

    def test_say_formats_read_back(self):
        for suffix, codec in SAY_SUFFIXES.items():
            with self.subTest(suffix):
                target = self.tmp / f"ответ{suffix}"
                done = self.run_bormo("say", "-o", str(target), PHRASE_A)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assert_phrase(" ".join(self.transcribe("--plain", str(target))), PHRASE_A, suffix)
                if shutil.which("ffprobe"):
                    self.assertEqual(probe_codec(target), codec)

    def test_say_overwrites(self):
        target = self.tmp / "ответ.ogg"
        for phrase in (PHRASE_A, PHRASE_B):
            self.assertEqual(self.run_bormo("say", "-o", str(target), phrase).returncode, 0)
        self.assert_phrase(" ".join(self.transcribe("--plain", str(target))), PHRASE_B, "перезапись")


def letter_mismatch(text, reference):
    """Доля букв эталона, на которые расходится текст: расстояние Левенштейна по буквам."""
    got, want = (re.sub(r"[^а-яё]", "", s.lower().replace("ё", "е")) for s in (text, reference))
    row = list(range(len(want) + 1))
    for i, letter in enumerate(got, 1):
        previous, row[0] = row[0], i
        for j, expected in enumerate(want, 1):
            previous, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, previous + (letter != expected))
    return row[-1] / max(len(want), 1)


def probe_codec(path):
    """Кодек первой звуковой дорожки по ffprobe."""
    done = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_name",
                           "-of", "csv=p=0", str(path)], capture_output=True, text=True, check=False)
    return done.stdout.strip()


def options_of(help_text):
    """{ключ: [значения]} из раздела ключей справки команды."""
    found = {}
    for line in help_text.splitlines():
        match = OPTION_LINE.match(line)
        if match:
            for option, choices in OPTION.findall(match[1].split("  ")[0]):
                found[option] = choices.split(",") if choices else []
    return dict(sorted(found.items()))


def difference(left, right, path=""):
    """Что есть в left и нет в right: пути вида "say/--engine/silero"."""
    if isinstance(left, dict):
        if not isinstance(right, dict):
            return [path or "/"]
        return [item for key, value in left.items()
                for item in ([f"{path}/{key}"] if key not in right else difference(value, right[key], f"{path}/{key}"))]
    if isinstance(left, list):
        right = right if isinstance(right, list) else []
        return [f"{path}/{item}" for item in left if item not in right]
    return [] if left == right else [f"{path}={left}"]


if __name__ == "__main__":
    unittest.main()
