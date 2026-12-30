"""`bormo transcribe`: настоящая команда на подменных моделях.

Чтение файлов - test_audiofile.py, фразы из звука и ход работы - тесты Rust (voice/recording, command/transcribe).
"""

import hashlib
import json
import os
import shutil
import signal
import sys
import time
import unittest
from unittest import mock

import golden
import numpy as np

from bormotograf.voice import playback
from tests import audiofiles, daemon, fakemodels
from tests.bormo import Bormo
from tests.daemon import until

AUDIO = golden.FOLDER / "audio"
CALL = "[00:00:00] собеседник: алло\n[00:00:02] я: привет\n[00:00:04] собеседник: как дела\n"


class Files(unittest.TestCase):
    """Каталог с файлами звука и команды в нём; own - без общего процесса, моделями самой команды."""

    def setUp(self):
        self.bormo = Bormo(self)
        self.folder = self.bormo.tmp / "записи"
        self.folder.mkdir()
        self.log = self.bormo.tmp / "models.log"
        self.bormo.env[fakemodels.LOG] = str(self.log)

    def file(self, name, sound="mono-16k.wav"):
        path = self.folder / name
        shutil.copyfile(AUDIO / sound, path)
        return str(path)

    def own(self, *args, **options):
        return self.bormo("transcribe", *args, BORMO_NO_SERVER="1", **options)

    def models(self):
        """Какие модели запускались."""
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []

    def names(self):
        return sorted(path.name for path in self.folder.iterdir())


@unittest.skipUnless(daemon.available(), "нет помощника с подменёнными устройствами")
class TranscribeTest(Files):
    def test_by_daemon_and_by_itself(self):
        """Короткий файл разбирает общий процесс, без него - сама команда, с тем же выводом."""
        path = self.file("голос.wav")
        self.assertEqual(self.bormo.ok("transcribe", path), "[00:00:00] файл голос.wav\n" if sys.platform != "darwin"
                         else "[00:00:00] файл audio.wav\n")  # в macOS общему процессу - копия (#111)
        self.assertTrue(self.bormo.has_server())
        done = self.own(path)
        self.assertEqual((done.returncode, done.stdout), (0, "[00:00:00] файл голос.wav\n"))
        self.assertIn("# чтение голос.wav", done.stderr)

    def test_call_by_tracks(self):
        path = self.file("звонок.mka", "call.mka")
        self.assertEqual(self.own(path).stdout, CALL)
        named = self.own("--me", "Ира", "--them", "Олег", "--plain", path).stdout
        self.assertEqual(named, "Олег: алло\nИра: привет\nОлег: как дела\n")

    def test_several_files_with_one_model(self):
        first, second = self.file("а.wav"), self.file("б.wav")
        done = self.own(first, second)
        self.assertEqual(done.stdout, f"== {first}\n[00:00:00] файл а.wav\n== {second}\n[00:00:00] файл б.wav\n")
        self.assertEqual(self.models(), ["recognize ru-en"])
        refused = self.own(first, second, "-o", str(self.folder / "x.txt"))
        self.assertEqual((refused.returncode, refused.stderr), (1, "-o - только для одного файла\n"))

    def test_model_chosen(self):
        self.own("--asr", "ru", self.file("а.wav"))
        self.assertEqual(self.models(), ["recognize ru"])

    def test_text_in_stdout_and_file(self):
        path, out = self.file("голос.wav"), self.folder / "x.txt"
        done = self.own(path, "-o", str(out))
        self.assertEqual(done.stdout, "[00:00:00] файл голос.wav\n")
        self.assertEqual(out.read_bytes().decode(), done.stdout)
        self.assertIn(f"# голос.wav -> {out}", done.stderr)

    @unittest.skipIf(sys.platform == "win32", "нет | head")
    def test_file_written_even_if_stdout_closed(self):
        """transcribe -o x.txt | head: stdout закрыт раньше конца - файл всё равно записан (#139)."""
        out = self.folder / "x.txt"
        reading, writing = os.pipe()
        os.close(reading)
        with open(writing, "wb") as closed:
            process = self.bormo.start("transcribe", self.file("голос.wav"), "-o", str(out), stdout=closed)
        process.wait(30)
        self.assertEqual(out.read_text(encoding="utf-8"), "[00:00:00] файл голос.wav\n")

    def test_wrong_files_told_before_models(self):
        """Опечатка в имени - сразу, а не после загрузки модели (#238); так же и место для расшифровки (#139)."""
        good = self.file("голос.wav")
        cases = (((good, str(self.folder / "нет.wav")), r"^не прочитать .*нет\.wav: нет такого файла$"),
                 ((str(self.folder),), r"^не прочитать .*записи: это каталог, а не файл$"),
                 ((good, "-o", str(self.folder / "нет" / "x.txt")),
                  r"^не записать расшифровку в .*x\.txt: нет такого каталога$"))
        for args, expected in cases:
            with self.subTest(expected):
                done = self.own(*args)
                self.assertEqual((done.returncode, done.stdout), (1, ""))
                self.assertRegex(done.stderr.strip(), expected)
        self.assertEqual(self.models(), [])

    def test_failure_leaves_no_blank_file(self):
        """Не звук или не загрузилась модель: пустой расшифровки не остаётся, причина - с именем файла."""
        path, out = self.file("не звук.wav"), self.folder / "x.txt"
        for env in ({}, {"BORMO_NO_SERVER": "1"}):
            done = self.bormo("transcribe", path, "-o", str(out), **env)
            self.assertEqual(done.returncode, 1)
            self.assertIn(f"{path}: нет звуковой дорожки", done.stderr)
        broken = self.bormo.tmp / "broken"
        broken.touch()
        done = self.own(path, "-o", str(out), **{fakemodels.BROKEN: str(broken)})
        self.assertIn("модель не скачалась", done.stderr)
        self.assertEqual(self.names(), ["не звук.wav"])

    @unittest.skipIf(sys.platform == "win32", "Ctrl+C одному процессу не послать")
    def test_interrupted_at_once(self):
        """Ctrl+C посреди записи: команда выходит сразу, заготовки и модели не остаётся."""
        self.bormo.env.update({fakemodels.SLOW: "60", "BORMO_NO_SERVER": "1"})
        process = self.bormo.start("transcribe", self.file("голос.wav"), "-o", str(self.folder / "x.txt"),
                                   start_new_session=True)
        until(self.models, 30)
        self.assertEqual(self.names(), ["x.txt", "голос.wav"])
        started = time.monotonic()
        os.killpg(process.pid, signal.SIGINT)
        process.wait(10)
        self.assertLess(time.monotonic() - started, 5)
        self.assertNotEqual(process.returncode, 0)
        self.assertNotIn("Traceback", process.stderr.read())
        until(lambda: self.names() == ["голос.wav"], 5, self.names)

    def test_prompts_of_agent(self):
        """Когда во время записи звучали подсказки агента, распознавание знает (#144)."""
        path = self.file("запись.mka", "call.mka")
        now = time.time()
        log = self.bormo.home / "playing" / "log"
        log.parent.mkdir()
        log.write_text(f"{now - 100} {now - 98} -\n"  # до записи
                       f"{now + 10} {now + 13} -\n"  # подсказка во время записи
                       f"{now + 20} {now + 22} laptop\n", encoding="utf-8")  # на другой машине
        with mock.patch.dict(os.environ, {"BORMO_MODELS": str(self.bormo.home)}):
            playback.save_said(path, now, now + 60)
            self.assertEqual(self.own(path).stdout, "[00:00:00] файл запись.mka, подсказки 10-13\n")
            # запись по тому же пути перезаписали, подсказок в ней не было: прежние отметки - не её
            playback.save_said(path, now + 1000, now + 1060)
        self.assertEqual(self.own(path).stdout, "[00:00:00] файл запись.mka\n")


@unittest.skipUnless(daemon.available(), "нет помощника с подменёнными устройствами")
class SpeakersTest(Files):
    """Кто сказал: `transcribe --speakers`, `speakers`, `name`, `voices` - весь путь."""

    MEETING = ("[00:00:00] {0}: начнём\n[00:00:03] {1}: у меня всё готово, осталось только проверить\n"
               "[00:00:05] {0}: хорошо\n")

    def setUp(self):
        super().setUp()
        self.meeting = self.file("встреча.mka", "call.mka")
        self.transcript = self.folder / "встреча.txt"

    def label(self, *options):
        done = self.own("--speakers", self.meeting, *options)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def reference(self):
        return json.loads((self.bormo.home / "voices" / "reference.json").read_text(encoding="utf-8"))

    def test_meeting(self):
        two = self.MEETING.format("Говорящий 1", "Говорящий 2")
        self.assertEqual(self.label(), two)
        self.assertEqual(self.transcript.read_text(encoding="utf-8"), two)
        self.label()  # прежняя расшифровка, может быть, уже с именами: новая - рядом (#42)
        self.assertEqual(self.names(), ["встреча-2.txt", "встреча.mka", "встреча.txt"])
        self.assertEqual(self.label("--num-speakers", "1"), self.MEETING.format("Говорящий 1", "Говорящий 1"))
        self.assertIn("voiceprint ", self.models())

    def test_call_only_others_divided(self):
        done = self.own("--speakers", "--me", "Ира", self.file("звонок.mka", "call.mka"))
        self.assertEqual(done.stdout, "[00:00:00] Говорящий 1: алло\n[00:00:02] Ира: привет\n"
                                      "[00:00:04] Говорящий 2: как дела\n")

    def test_names_remembered(self):
        """Имена: в расшифровку и в справочник; следующая запись - уже с ними. Перепутали - обмен одной командой."""
        self.label()
        path = str(self.transcript)
        self.assertEqual(self.bormo.ok("speakers", path),
                         "== Говорящий 1: реплик 2\n== Говорящий 2: реплик 1\n"
                         "   [00:00:03] у меня всё готово, осталось только проверить\n")
        self.assertEqual(self.bormo.ok("name", path, "Говорящий 1=Иванов", "Говорящий 2=Петров"),
                         "имена подставлены: 2, реплик: 3, голосов запомнено: 2\n")
        self.assertEqual(self.transcript.read_text(encoding="utf-8"), self.MEETING.format("Иванов", "Петров"))
        self.assertEqual(self.reference(), {"Иванов": [[1.0, 0.0]], "Петров": [[0.0, 1.0]]})
        self.bormo.ok("name", path, "Иванов=Петров", "Петров=Иванов")
        self.assertEqual(self.reference(), {"Иванов": [[0.0, 1.0]], "Петров": [[1.0, 0.0]]})
        self.bormo.ok("name", path, "Петров=Сидоров")  # у прежнего человека голоса не остаётся
        self.assertEqual(self.reference(), {"Иванов": [[0.0, 1.0]], "Сидоров": [[1.0, 0.0]]})
        self.assertEqual(self.label(), self.MEETING.format("Сидоров", "Иванов"))
        self.assertEqual(self.bormo.ok("voices"), "Иванов: записей 1\nСидоров: записей 1\n")
        self.assertEqual(self.bormo.ok("voices", "--forget", "Иванов"), "'Иванов' удалён из справочника\n")
        self.assertEqual(list(self.reference()), ["Сидоров"])
        records = (self.bormo.home / "voices" / "records").glob("*.json")
        self.assertNotIn("Иванов", "".join(path.read_text(encoding="utf-8") for path in records))

    def test_record_named_reference_keeps_reference(self):
        """Запись reference.mka: её отпечатки не затирают справочник голосов (reference.json)."""
        self.label()
        self.bormo.ok("name", str(self.transcript), "Говорящий 1=Иванов")
        before = self.reference()
        self.own("--speakers", self.file("reference.mka", "call.mka"))
        self.assertEqual(self.reference(), before)

    @unittest.skipIf(sys.platform == "win32", "права Windows - другие")
    def test_prints_only_for_owner(self):
        """Отпечатки голосов - биометрия: каталог и файлы читает только владелец."""
        self.label()
        voices = self.bormo.home / "voices"
        for path in (voices, *voices.rglob("*")):
            self.assertEqual(path.stat().st_mode & 0o077, 0, path)

    def test_same_name_in_two_folders_moved_and_older(self):
        """Расшифровки с одним именем в разных каталогах не делят файл отпечатков; перемещённая расшифровка
        и отпечатки прежней версии (по одному имени) находятся."""
        self.label()
        moved = self.bormo.tmp / "встреча.txt"
        self.transcript.rename(moved)
        self.assertIn("голосов запомнено: 1", self.bormo.ok("name", str(moved), "Говорящий 1=Иванов"))
        records = self.bormo.home / "voices" / "records"
        self.label()  # снова прежний путь: своего файла отпечатков он не отдал
        self.assertEqual(len(list(records.iterdir())), 1)
        moved.unlink()
        self.own("--speakers", self.meeting, "-o", str(moved))
        self.assertEqual(len(list(records.iterdir())), 2)
        for path in records.iterdir():
            path.replace(self.bormo.home / "voices" / "встреча.json")  # до 0.7.0 - рядом со справочником
        self.assertIn("голосов запомнено: 1", self.bormo.ok("name", str(moved), "Говорящий 1=Петров"))

    def test_old_prints_forgotten(self):
        """Отпечатки записей хранятся месяц, справочник - всегда."""
        voices = self.bormo.home / "voices"
        voices.mkdir()
        old = time.time() - 40 * 86400
        for name in ("reference.json", "старая.json", "новая.json"):
            (voices / name).write_text("{}", encoding="utf-8")
        for name in ("reference.json", "старая.json"):
            os.utime(voices / name, (old, old))
        self.label()
        self.assertEqual(sorted(path.name for path in voices.glob("*.json")), ["reference.json", "новая.json"])

    def test_wrong_names_leave_transcript(self):
        """Имя с двоеточием, скобкой или переводом строки сломало бы разбор расшифровки (#138)."""
        text = "[00:00:01] Говорящий 1: привет\n"
        self.transcript.write_text(text, encoding="utf-8")
        for pair, expected in (("Говорящий 1=Иванов: директор", "без двоеточия"), ("Говорящий 1=Анна\nextra", "без дв"),
                               ("Говорящий 1=[Анна]", "без двоеточия"), ("Говорящий 1", "нужно 'Говорящий N=Имя'"),
                               ("Говорящий 7=Иванов", "нет говорящих: Говорящий 7")):
            with self.subTest(pair):
                done = self.bormo("name", str(self.transcript), pair)
                self.assertEqual(done.returncode, 1)
                self.assertIn(expected, done.stderr)
        self.assertEqual(self.transcript.read_text(encoding="utf-8"), text)

    def test_unreadable_transcripts(self):
        (self.folder / "двоичный.txt").write_bytes(b"\xff\xfe\x00[")
        for name, reason in (("нет.txt", "нет такого файла"), ("двоичный.txt", "не текст в UTF-8"),
                             ("", "это каталог, а не файл")):
            path = str(self.folder / name) if name else str(self.folder)
            for command in (("speakers", path), ("name", path, "А=Б")):
                done = self.bormo(*command)
                self.assertEqual((done.returncode, done.stderr), (1, f"не прочитать {path}: {reason}\n"))

    def test_transcript_edited_in_windows(self):
        """Метка в начале файла (Блокнот) и переводы строк Windows разбору не мешают и остаются (#272)."""
        self.transcript.write_bytes("\ufeff[00:00:01] Говорящий 1: привет\r\n[00:00:03] я: да\r\n".encode())
        self.assertEqual(self.bormo.ok("speakers", str(self.transcript)),
                         "== Говорящий 1: реплик 1\n== я: реплик 1\n")
        self.bormo.ok("name", str(self.transcript), "Говорящий 1=Анна")
        self.assertEqual(self.transcript.read_bytes().decode(), "\ufeff[00:00:01] Анна: привет\r\n[00:00:03] я: да\r\n")

    def test_voice_added_from_record(self):
        """voices --add: у записи звонка - только дорожка "микрофон" (#232); мало речи - отказ."""
        self.assertEqual(self.bormo.ok("voices"), "справочник голосов пуст: имена появятся после `bormo name`\n")
        done = self.bormo("voices", "--add", "Я", self.file("звонок.mka", "call.mka"))
        self.assertEqual(done.returncode, 1)
        self.assertRegex(done.stderr, r"^в записи [23] с речи, нужно не меньше 10 с$")  # обе дорожки - 5 с
        ten = self.folder / "речь.wav"
        audiofiles.write_wav(ten, np.tile(audiofiles.decode(AUDIO / "mono-16k.wav", 0), 5))
        self.assertRegex(self.bormo.ok("voices", "--add", "Я", str(ten)), r"^голос 'Я' запомнен: \d+ с речи, "
                                                                          r"записей у него 1$")
        self.assertEqual(list(self.reference()), ["Я"])


@unittest.skipUnless(daemon.available(), "нет помощника с подменёнными устройствами")
class TranscriptTest(unittest.TestCase):
    """Расшифровка ли это: MCP-сервер спрашивает, прежде чем `name` исправит файл (#138)."""

    def setUp(self):
        self.folder = daemon.temporary(self)
        patcher = mock.patch.dict(os.environ, {"BORMO_MODELS": str(self.folder / "home")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def is_transcript(self, name, text):
        from bormotograf.core import helper

        path = self.folder / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return helper.ask("transcript", str(path), timeout=20)["transcript"]

    def test_by_lines(self):
        cases = {"звонок.txt": ("[00:00:01] Говорящий 1: привет\n\n[00:01:02] да\n", True),
                 "bom.txt": ("\ufeff[00:00:01] Говорящий 1: привет\n", True),
                 "live.txt": ("[10:00:00 собеседник] здравствуйте\n", True),
                 "два.txt": ("== a.mkv\n[00:00:01] привет\n== b.mkv\n[00:00:02] да\n", True),
                 "config.yaml": ("name: prod\ncurrent-context: prod\n", False),
                 "статья.md": ("[1] Иванов: статья\n", False),
                 "пустой.txt": ("", False)}
        for name, (text, expected) in cases.items():
            self.assertEqual(self.is_transcript(name, text), expected, name)

    def test_prints_of_same_named_record_do_not_count(self):
        """Отпечатки расшифровки calls/meeting.md не делают расшифровкой project/meeting.md."""
        records = self.folder / "home" / "voices" / "records"
        records.mkdir(parents=True)
        real = (self.folder / "calls" / "meeting.md").resolve()
        name = f"meeting-{hashlib.sha1(str(real).encode()).hexdigest()[:8]}.json"
        (records / name).write_text("{}", encoding="utf-8")
        plain = "current-context: prod\n"  # --plain: отметок времени нет, а отпечатки есть
        self.assertFalse(self.is_transcript("project/meeting.md", plain))
        self.assertTrue(self.is_transcript("calls/meeting.md", plain))


if __name__ == "__main__":
    unittest.main()
