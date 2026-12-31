"""Команда bormo снаружи, как её видит пользователь: запуск и сравнение вывода с эталоном.

Не импортирует bormotograf: проверяет любую сборку команды. По умолчанию -
bormo рядом с этим Python (окружение разработки), другую сборку задаёт
BORMO_BIN - путь к исполняемому файлу. Эталоны - tests/golden/ (golden.py).

Файлы звука (AudioFilesTest, спецификация audio-files, #232) - на эталонах
tests/golden/audio/; сценарии с распознаванием и синтезом идут, только если
задана BORMO_BLACKBOX_MODELS=1: bormo с уже скачанными моделями, окружение - как
у пользователя (BORMO_MODELS, HOME не подменяются).

Звуковые устройства (AudioDevicesTest, спецификация audio-devices, #232) - на
подменённых устройствах помощника (fakedevices.py) и подменённых моделях
(fakemodels.py): без железа и без скачивания моделей.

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
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import fakedevices
import fakemodels
import golden
import numpy as np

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

    @unittest.skipIf(os.environ.get("BORMO_BIN"), "у программы без Python голосов Silero нет (#237)")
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

    def test_joined_files(self):
        """Склеенный Ogg и m4a с правками не по порядку: обе фразы, как их играет плеер (#258, #259)."""
        for name, phrases in (("joined.ogg", (PHRASE_A, PHRASE_B)), ("montage.m4a", (PHRASE_B, PHRASE_A))):
            with self.subTest(name):
                self.assert_phrase(" ".join(self.transcribe("--plain", str(AUDIO / name))), " ".join(phrases), name)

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


HEADSET = ("headset", "Гарнитура")
HDMI = ("hdmi", "HDMI")
MONITOR = ("headset.monitor", "Monitor of Гарнитура", {"loopback": True})
DEVICE_TIMEOUT_S = 60
SAY_RATE = 16000  # подменённый синтез (fakemodels.py): тишина по 0.05 с на букву, 16 кГц
SAY_S_PER_LETTER = 0.05
OPEN_DEVICE_S = 0.5  # спецификация: на открытие устройства
CLIENT_START_S = 1.0  # запуск процесса bormo на машине CI: в спецификацию не входит


@unittest.skipUnless(fakedevices.supported(bormo_command()), "эта сборка bormo не умеет подменённые устройства")
class AudioDevicesTest(unittest.TestCase):
    """Звуковые устройства (спецификация audio-devices, #232) на подменённых устройствах помощника."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        for name in ("home", "run", "config", "user"):
            (self.tmp / name).mkdir()
        # свой HOME: в macOS запись идёт через Бормотограф.app, а общее приложение пересобралось бы из
        # помощника этой сборки, и macOS заново спросила бы разрешения у установленного bormo
        self.env = {**os.environ, "HOME": str(self.tmp / "user"), "BORMO_MODELS": str(self.tmp / "home"),
                    "XDG_RUNTIME_DIR": str(self.tmp / "run"),
                    "XDG_CONFIG_HOME": str(self.tmp / "config"), **fakemodels.env(),
                    "BORMO_NO_UPDATE_CHECK": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        for name in ("BORMO_MIC", "BORMO_SPEAKER", "BORMO_NO_SERVER", "BORMO_ASR"):
            self.env.pop(name, None)
        self.addCleanup(self.stop_server)

    def devices(self, outputs=(HEADSET, HDMI), inputs=(MONITOR, HEADSET, ("webcam", "Веб-камера")), **defaults):
        """Подменённые устройства для следующих команд."""
        fake = fakedevices.FakeDevices(list(outputs), list(inputs), **defaults)
        self.addCleanup(fake.cleanup)
        fake.write()
        self.env.update(fake.env)
        return fake

    def run_bormo(self, *args, stdin=None, **env):
        return subprocess.run([*bormo_command(), *args], input=stdin, capture_output=True, text=True,
                              encoding="utf-8", env={**self.env, **env}, timeout=DEVICE_TIMEOUT_S, check=False)

    def stop_server(self):
        subprocess.run([*bormo_command(), "serve", "--stop"], capture_output=True, env=self.env,
                       timeout=DEVICE_TIMEOUT_S, check=False)

    def ok(self, *args, **env):
        done = self.run_bormo(*args, **env)
        self.assertEqual(done.returncode, 0, f"bormo {' '.join(args)}: {done.stderr}")
        return done.stdout

    def defaults(self, listing):
        """(выход, вход) по умолчанию из вывода bormo devices; входа нет - None."""
        line = next(line for line in listing.splitlines() if line.startswith("По умолчанию:"))
        match = re.match(r"По умолчанию: выход '(.*)', вход (?:'(.*)'|- нет)$", line)
        self.assertIsNotNone(match, line)
        return match[1], match[2]

    def remember_config(self, **saved):
        folder = self.tmp / "config" / "bormotograf"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "config.json").write_text(json.dumps({"devices": saved}, ensure_ascii=False), encoding="utf-8")

    def test_list(self):
        """Выходы и входы с id, без мониторов, и выбор по умолчанию."""
        self.devices()
        listing = self.ok("devices")
        for line in ("  Гарнитура  [headset]", "  HDMI  [hdmi]", "  Веб-камера  [webcam]"):
            self.assertIn(line, listing)
        self.assertNotIn("Monitor", listing)
        self.assertEqual(self.defaults(listing), ("Гарнитура", "Гарнитура"))

    def test_mcp_devices(self):
        """Инструмент MCP devices перечисляет те же устройства с id."""
        self.devices()
        messages = [*MCP_LIST[:2], {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                    "params": {"name": "devices", "arguments": {}}}]
        done = self.run_bormo("mcp", stdin="".join(json.dumps(m) + "\n" for m in messages))  # stdin сразу закрыт (#245)
        reply = next(json.loads(line) for line in done.stdout.splitlines() if re.search(r'"id": ?3\b', line))
        text = reply["result"]["content"][0]["text"]
        for part in ("Гарнитура  [headset]", "HDMI  [hdmi]", "Веб-камера  [webcam]"):
            self.assertIn(part, text)

    def test_without_microphone(self):
        """Без входов: devices - "нет" и код 0, chat - ошибка "нет микрофона"."""
        self.devices(inputs=(MONITOR,))
        listing = self.ok("devices")
        self.assertRegex(listing, r"Входы \(--mic\):\n  нет\n")
        self.assertEqual(self.defaults(listing)[1], None)
        done = self.run_bormo("chat")
        self.assertNotEqual(done.returncode, 0)
        self.assertTrue(done.stderr.strip().splitlines()[-1].startswith("нет микрофона"), done.stderr)

    def test_remembered_by_previous_version(self):
        """Запомненное версией 0.20.0 (имя устройства в config.json) находится и сейчас."""
        self.devices()
        self.remember_config(mic="Веб-камера")
        self.assertEqual(self.defaults(self.ok("devices"))[1], "Веб-камера")

    def test_part_of_name_and_unknown(self):
        self.devices(inputs=(("builtin", "Built-in Audio"), ("c310", "Webcam C310 Mono")))
        self.assertIn("микрофон по умолчанию: Webcam C310 Mono", self.ok("devices", "--mic", "webcam"))
        done = self.run_bormo("devices", "--mic", "нет-такого")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("нет-такого", done.stderr)
        self.assertIn("Built-in Audio (builtin)", done.stderr)
        self.assertIn("Webcam C310 Mono (c310)", done.stderr)

    def test_key_over_variable_and_remembered(self):
        self.devices(inputs=(HEADSET, ("webcam", "Веб-камера"), ("usb", "USB Audio")))
        self.remember_config(mic="Гарнитура")
        self.assertIn("# слушаю: USB Audio", self.first_stderr_lines(["chat", "--mic", "usb"], "# слушаю",
                                                                      BORMO_MIC="камера"))

    def test_variable_over_remembered(self):
        self.devices()
        self.remember_config(mic="Гарнитура")
        self.assertEqual(self.defaults(self.ok("devices", BORMO_MIC="камера"))[1], "Веб-камера")

    def test_remember_and_forget(self):
        self.devices()
        self.assertIn("выход по умолчанию: HDMI", self.ok("devices", "--speaker", "hdmi"))
        self.assertEqual(self.defaults(self.ok("devices"))[0], "HDMI")
        self.assertIn("забыты", self.ok("devices", "--reset"))
        self.assertEqual(self.defaults(self.ok("devices"))[0], "Гарнитура")

    def test_linux_headset_input_by_default(self):
        """Вход карты выхода по умолчанию (гарнитура), а не системный вход по умолчанию (веб-камера)."""
        self.devices(outputs=(("alsa_output.usb-headset.analog-stereo", "Гарнитура"),),
                     inputs=(("alsa_input.usb-webcam.mono", "Веб-камера"),
                             ("alsa_input.usb-headset.analog-stereo", "Микрофон гарнитуры")),
                     default_input="alsa_input.usb-webcam.mono")
        self.assertEqual(self.defaults(self.ok("devices"))[1], "Микрофон гарнитуры")

    def test_system_default_input(self):
        """Windows и macOS: вход по умолчанию в системе; macOS без него - первый вход."""
        self.devices(inputs=(("1", "Микрофон"), ("2", "USB Audio")), default_input="2")
        self.assertEqual(self.defaults(self.ok("devices"))[1], "USB Audio")
        fake = self.devices(inputs=(("1", "Микрофон"), ("2", "USB Audio")))
        fake.default_input = None
        fake.write()
        self.assertEqual(self.defaults(self.ok("devices"))[1], "Микрофон")

    def test_input_before_monitor(self):
        name = "Built-in Audio Analog Stereo"
        self.devices(outputs=(("alsa_output.pci.analog-stereo", name),),
                     inputs=(("alsa_output.pci.analog-stereo.monitor", f"Monitor of {name}", {"loopback": True}),
                             ("alsa_input.pci.analog-stereo", name)))
        self.assertIn(f"микрофон по умолчанию: {name}\n", self.ok("devices", "--mic", "built-in"))
        self.assertIn(f"микрофон по умолчанию: Monitor of {name}", self.ok("devices", "--mic", "monitor of"))

    def test_say_plays_whole(self):
        """Ответ звучит целиком: на выход приходит весь звук, команда длится столько же."""
        fake = self.devices()
        self.ok("say", "Да.")  # фоновый процесс запущен: дальше - только воспроизведение
        text = "а" * 100
        started = time.monotonic()
        self.ok("say", text)
        took = time.monotonic() - started
        expected = len(text) * SAY_S_PER_LETTER
        played = len(fake.played("headset")) / SAY_RATE - len("Да.") * SAY_S_PER_LETTER
        self.assertAlmostEqual(played, expected, delta=0.05)
        self.assertGreaterEqual(took, expected)
        self.assertLess(took, expected + OPEN_DEVICE_S + CLIENT_START_S)

    def test_say_on_output_by_part_of_name(self):
        fake = self.devices()
        self.ok("say", "--speaker", "hdmi", "текст")
        self.assertGreater(len(fake.played("hdmi")), 0)
        self.assertEqual(len(fake.played("headset")), 0)

    def test_raw_mic_message(self):
        self.devices(inputs=(("mic", "Микрофон", {"raw": False}),))
        lines = self.first_stderr_lines(["chat", "--raw-mic"], "# слушаю")
        if sys.platform == "win32":
            log = (self.tmp / "home" / "server.log")
            deadline = time.monotonic() + 10
            while "режим RAW" not in (log.read_text(encoding="utf-8") if log.exists() else "") \
                    and time.monotonic() < deadline:
                time.sleep(0.2)
            self.assertIn("микрофон не поддерживает режим RAW, пишу как обычно",
                          "\n".join(lines) + log.read_text(encoding="utf-8"))
        else:
            self.assertIn("# --raw-mic действует только на микрофоне Windows", lines)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                         "record: нужны ffmpeg и ffprobe")
    def test_record_silence_and_failed_device(self):
        """Тишина на выходе - дорожка непрерывна; микрофон отказал - сообщение и тишина до конца."""
        rate = fakedevices.FILE_RATE
        tone = (0.3 * np.sin(2 * np.pi * 440 * np.arange(rate) / rate)).astype(np.float32)
        fake = self.devices(inputs=(MONITOR, (*HEADSET, {"fail_after": 2})))
        fake.sound("headset.monitor", np.concatenate([tone, np.zeros(3 * rate, np.float32), tone]))
        fake.sound("headset", np.tile(tone, 6))
        folder = self.tmp / "config" / "bormotograf"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "record.json").write_text(json.dumps({"mic": "auto", "speaker": "auto", "mix": False,
                                                        "video": "none"}), encoding="utf-8")
        target = self.tmp / "запись.mka"
        proc = subprocess.Popen([*bormo_command(), "record", "-o", str(target)], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=self.env, text=True, encoding="utf-8")
        deadline = time.monotonic() + DEVICE_TIMEOUT_S
        while not target.exists() and proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.1)  # запуск на медленной машине - несколько секунд, запись - после него
        time.sleep(6)
        self.ok("record", "--stop")
        _, err = proc.communicate(timeout=DEVICE_TIMEOUT_S)
        self.assertRegex(err, r"устройство отказало.*Гарнитура|Гарнитура.*устройство отказало")
        mic, them = (decode_track(target, i) for i in range(2))
        self.assertAlmostEqual(len(mic) / rate, len(them) / rate, delta=0.3)
        self.assertGreater(len(them) / rate, 4.5)
        self.assertGreater(float(np.abs(mic[:rate]).max()), 0.2)
        self.assertEqual(float(np.abs(mic[3 * rate:]).max()), 0.0)  # после отказа - тишина

    def test_failed_device_without_server(self):
        """Отказ микрофона без фонового процесса: check, chat и live выходят с причиной, а не молчат (#248)."""
        self.devices(inputs=(MONITOR, (*HEADSET, {"fail_after": 0.5})))
        for args in (("check",), ("chat",), ("live",)):
            with self.subTest(command=args[0]):
                done = self.run_bormo(*args, BORMO_NO_SERVER="1")
                self.assertNotEqual(done.returncode, 0, done.stderr)
                self.assertIn("устройство отказало", done.stderr.strip().splitlines()[-1], done.stderr)

    @unittest.skipUnless(sys.platform.startswith("linux"), "звуковой сервер - PulseAudio или PipeWire в Linux")
    def test_no_sound_server(self):
        empty = self.tmp / "run"
        env = {k: v for k, v in self.env.items() if k not in (fakedevices.ENV, "PULSE_SERVER")}
        done = subprocess.run([*bormo_command(), "devices"], capture_output=True, text=True, encoding="utf-8",
                              env={**env, "XDG_RUNTIME_DIR": str(empty)}, timeout=DEVICE_TIMEOUT_S, check=False)
        self.assertNotEqual(done.returncode, 0)
        self.assertTrue(done.stderr.strip().splitlines()[-1].startswith("нет связи со звуковым сервером"),
                        done.stderr)

    @unittest.skipIf(sys.platform == "win32", "вопросы record --setup - в терминале, псевдотерминал - не Windows")
    @unittest.skipUnless(sys.platform == "darwin" or shutil.which("ffmpeg"), "record в Linux без ffmpeg не начнётся")
    def test_record_setup_offers_same_devices(self):
        import pty

        self.devices(inputs=(MONITOR, HEADSET, ("webcam", "Веб-камера")))
        leader, follower = pty.openpty()
        proc = subprocess.Popen([*bormo_command(), "record", "--setup"], stdin=follower, stdout=follower,
                                stderr=follower, env=self.env, close_fds=True)
        os.close(follower)
        seen = read_until(leader, "номер", DEVICE_TIMEOUT_S)
        proc.kill()
        proc.wait()
        os.close(leader)
        self.assertIn("Ваш микрофон:", seen)
        question = seen[seen.index("Ваш микрофон:"):]
        for option in ("как в bormo", "Гарнитура", "Веб-камера", "не записывать"):
            self.assertIn(option, question)
        self.assertNotIn("Monitor", question)

    def first_stderr_lines(self, args, until, **env):
        """Строки stderr команды до строки, начинающейся с until (или до выхода); затем остановить."""
        proc = subprocess.Popen([*bormo_command(), *args], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                stdin=subprocess.DEVNULL, env={**self.env, **env}, text=True, encoding="utf-8")
        lines = []
        timer = threading.Timer(DEVICE_TIMEOUT_S, proc.kill)
        timer.start()
        try:
            for line in proc.stderr:
                lines.append(line.rstrip("\n"))
                if line.startswith(until):
                    break
        finally:
            timer.cancel()
            proc.kill()
            proc.wait()
            proc.stderr.close()
        return lines


def decode_track(path, index):
    """Дорожка записи float32 моно 48 кГц (ffmpeg)."""
    done = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-map", f"0:{index}", "-f", "f32le", "-ac", "1",
                           "-ar", str(fakedevices.FILE_RATE), "-"], capture_output=True, check=True)
    return np.frombuffer(done.stdout, dtype="<f4")


def read_until(fd, marker, timeout):
    """Вывод псевдотерминала, пока не встретится marker."""
    import select

    data, deadline = b"", time.monotonic() + timeout
    while marker.encode() not in data and time.monotonic() < deadline:
        ready, _, _ = select.select([fd], [], [], 0.5)
        if ready:
            try:
                data += os.read(fd, 4096)
            except OSError:
                break
    return data.decode("utf-8", errors="replace")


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
