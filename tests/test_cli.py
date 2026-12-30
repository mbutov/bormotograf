"""Командная строка: ключи разбирает помощник, команды - без звука и моделей."""

import os
import sys
import tempfile
import unittest
from unittest import mock

from commandline import parsed, run

from bormotograf import cli, handlers
from bormotograf.commands import mcpsetup, report
from bormotograf.core import models


class ErrorMessagesTest(unittest.TestCase):
    """Ошибки входа и сети - сообщением и кодом, а не трассировкой или "сказано" (#145)."""

    def test_speed_must_be_positive(self):
        for speed in ("0", "-1", "abc"):
            code, _, err = run("say", "--speed", speed, "текст")
            self.assertEqual(code, 2, speed)
            self.assertIn("--speed", err)

    def test_setup_without_network(self):
        with mock.patch("bormotograf.core.models.gigaam", side_effect=OSError("нет сети")):
            code, _, _ = run("setup")
        self.assertIn("не удалось скачать модели: нет сети", str(code))

    def test_missing_files(self):
        for argv in (("speakers", "/нет/такого.txt"), ("name", "/нет/такого.txt", "А=Б"),
                     ("voices", "--add", "Я", "/нет/такого.wav"), ("transcribe", "/нет/такого.wav")):
            code, _, _ = run(*argv)
            self.assertRegex(str(code), r"^не прочитать /нет/такого\.(txt|wav): нет такого файла$", argv)

    def test_transcribe_checks_files_before_models(self):
        with mock.patch("bormotograf.voice.transcribe.transcribe") as transcribe:
            code, _, _ = run("transcribe", "/нет/такого.wav")
        transcribe.assert_not_called()
        self.assertIn("нет такого файла", str(code))

    def test_directory_instead_of_file(self):
        with tempfile.TemporaryDirectory() as folder:
            code, _, _ = run("transcribe", folder)
        self.assertEqual(str(code), f"не прочитать {folder}: это каталог, а не файл")


class SetupTest(unittest.TestCase):
    """bormo setup по группам (#127): что скачивается, сами загрузки подменены."""

    def setup(self, *argv, env=None):
        calls = []
        record = lambda kind: lambda *a: calls.append((kind, *a))
        with mock.patch("bormotograf.core.models.gigaam", side_effect=record("asr")), \
                mock.patch("bormotograf.core.models.vad", side_effect=record("vad")), \
                mock.patch("bormotograf.core.models.voice", side_effect=record("voice")), \
                mock.patch("bormotograf.core.models.embedding", side_effect=record("speakers")), \
                mock.patch("bormotograf.system.uvtool.ensure_silero", side_effect=record("torch")), \
                mock.patch("bormotograf.core.models.silero", side_effect=record("silero")), \
                mock.patch("bormotograf.core.models.stress", side_effect=record("stress")), \
                mock.patch("bormotograf.core.models.listing", return_value={"home": "home", "hub": "hub"}):
            code, _, err = run("setup", *argv, env=env)
        self.assertEqual(code, 0, err)
        return calls

    def test_default(self):
        self.assertEqual(self.setup(), [("asr", None), ("vad",), ("voice", "dmitri")])

    def test_asr_used(self):
        self.assertEqual(self.setup("--asr", "ru")[0], ("asr", "ru"))
        self.assertEqual([c for c in self.setup("--asr", "all") if c[0] == "asr"],
                         [("asr", name) for name in models.ASR])

    def test_voices(self):
        self.assertEqual(self.setup("--voice", "denis", "--voice", "xenia")[2:],
                         [("voice", "denis"), ("torch",), ("silero",), ("stress",)])  # голос Silero - как --silero
        self.assertEqual([c for c in self.setup("--voice", "all") if c[0] == "voice"],
                         [("voice", name) for name in models.VOICES])

    def test_silero_and_speakers(self):
        self.assertEqual(self.setup("--silero", "--speakers")[2:],
                         [("voice", "dmitri"), ("speakers",), ("torch",), ("silero",), ("stress",)])

    def test_full(self):
        self.assertEqual(self.setup("--full"),
                         [*(("asr", name) for name in models.ASR), ("vad",),
                          *(("voice", name) for name in models.VOICES), ("speakers",), ("torch",), ("silero",), ("stress",)])

    def test_unknown_voice_rejected(self):
        code, _, err = run("setup", "--voice", "никто")
        self.assertEqual(code, 2)
        self.assertIn("нет такого значения", err)

class SayTest(unittest.TestCase):
    def test_answer_from_background_process(self):
        with mock.patch("bormotograf.client.server.answer", return_value={"ok": True}) as answer:
            code, out, _ = run("say", "привет", "мир", "--speed", "1.2", env={"BORMO_SPEAKER": "наушники"})
        self.assertEqual(code, 0)
        self.assertEqual(out, "")
        kwargs = answer.call_args.kwargs
        self.assertEqual((kwargs["text"], kwargs["engine"], kwargs["speed"], kwargs["speaker"]),
                         ("привет мир", "piper", 1.2, "наушники"))  # выход из переменной - здесь, не в процессе

    def test_interrupted_and_note_printed(self):
        with mock.patch("bormotograf.client.server.answer",
                        return_value={"ok": True, "interrupted": True, "note": "микрофон не выключился"}):
            _, out, _ = run("say", "--mute-mic", "текст")
        self.assertIn("внимание: микрофон не выключился", out)
        self.assertIn(handlers.INTERRUPTED, out)

    def test_without_background_process_says_itself(self):
        with mock.patch("bormotograf.client.server.answer", return_value=None), \
                mock.patch("bormotograf.commands.talk.say") as say:
            run("say", "--voice", "denis", stdin="из канала\n")
        self.assertEqual(say.call_args.args[:3], ("из канала\n", "piper", "denis"))

    def test_note_without_background_process(self):
        """--mute-mic не выключил микрофон и без фонового процесса - строка для агента в stdout (#141)."""
        with mock.patch("bormotograf.client.server.answer", return_value=None), \
                mock.patch("bormotograf.commands.talk.say", return_value="микрофон не выключился"):
            code, out, _ = run("say", "--mute-mic", "текст")
        self.assertEqual(code, 0)
        self.assertIn("внимание: микрофон не выключился", out)

    def test_voice_chooses_engine_and_silero_installs_here(self):
        with mock.patch("bormotograf.client.server.answer", return_value={"ok": True}) as answer, \
                mock.patch("bormotograf.system.uvtool.ensure_silero") as packages, \
                mock.patch("bormotograf.core.models.silero") as model, \
                mock.patch("bormotograf.core.models.stress") as stress:
            run("say", "--voice", "xenia", "текст")
        self.assertEqual(answer.call_args.kwargs["engine"], "silero")
        packages.assert_called_once()
        model.assert_called_once()
        stress.assert_called_once()

    def test_dry_run_and_empty_text(self):
        with mock.patch("bormotograf.client.server.answer") as answer:
            code, out, _ = run("say", "-n", "Встреча 4 декабря")
            self.assertEqual((code, out), (0, "Встреча четвёртого декабря\n"))
            run("say", stdin="  \n")
        answer.assert_not_called()

    def test_errors(self):
        with mock.patch("bormotograf.client.server.answer") as answer:
            code, _, _ = run("say", "-o", "ответ.txt", "текст")
            self.assertIn("-o: файл звука", str(code))
            code, _, _ = run("say", "-o", os.path.join(os.sep, "нет-такого-каталога", "ответ.ogg"), "текст")
            self.assertIn("-o: нет каталога", str(code))  # до синтеза, а не ошибкой фонового процесса
            code, _, _ = run("say", "--engine", "piper", "--voice", "xenia", "текст")
            self.assertIn("--engine silero", str(code))
        answer.assert_not_called()


class CommandsTest(unittest.TestCase):
    def test_bad_asr_variable_rejected(self):
        code, _, err = run("chat", env={"BORMO_ASR": "large"})
        self.assertEqual(code, 2)
        self.assertIn("BORMO_ASR=large", err)

    def test_chat_options(self):
        with mock.patch("bormotograf.commands.talk.chat") as chat:
            run("chat", "--interrupt", "--typing", "--speech-events", "--asr", "ru", env={"BORMO_MIC": "гарнитура"})
        mic, host, out, flags, interrupt, voice, speech = chat.call_args.args
        self.assertEqual((mic, host, out, flags, interrupt, voice, speech),
                         ("гарнитура", None, None, ["typing"], True, None, True))

    def test_mic_gain(self):
        """Усиление тихого микрофона по умолчанию; off и system - флаги микрофона (#99)."""
        for args, env, flags in ((("chat",), {}, []),
                                 (("chat", "--mic-gain", "off"), {}, ["nogain"]),
                                 (("chat",), {"BORMO_MIC_GAIN": "system"}, ["sysgain"]),
                                 (("chat", "--mic-gain", "auto"), {"BORMO_MIC_GAIN": "off"}, [])):
            with mock.patch("bormotograf.commands.talk.chat") as chat:
                run(*args, env=env)
            self.assertEqual(chat.call_args.args[3], flags, (args, env))
        with mock.patch("bormotograf.commands.live.live") as live:
            run("live", "--mic-gain", "off")
        self.assertEqual(live.call_args.args[6], ["nogain"])
        code, _, _ = run("chat", env={"BORMO_MIC_GAIN": "громко"})
        self.assertIn("BORMO_MIC_GAIN=громко", str(code))

    def test_live_record_transcribe(self):
        with mock.patch("bormotograf.commands.live.live") as live:
            run("live", "--me", "Иван", "--them", "Анна", "-o", "звонок.txt")
        self.assertEqual(live.call_args.args[2:5], ("Иван", "Анна", "звонок.txt"))
        with mock.patch("bormotograf.commands.record.request_stop", return_value=1) as stop:
            code, _, _ = run("record", "--stop")
        self.assertEqual(code, 1)  # "запись не идёт"
        stop.assert_called_once()
        with mock.patch("bormotograf.voice.transcribe.transcribe") as transcribe, \
                mock.patch("bormotograf.handlers._ensure_readable"):
            run("transcribe", "a.m4a", "b.mp3", "--plain", "--speakers", "--num-speakers", "3")
        self.assertEqual(transcribe.call_args.args[:4], (["a.m4a", "b.mp3"], False, True, 3))

    def test_serve_and_update(self):
        with mock.patch("bormotograf.client.server.status", return_value=1) as status:
            self.assertEqual(run("serve", "--status")[0], 1)
        status.assert_called_once()
        code, _, err = run("update", "0.6.0", "--check-period", "1w")
        self.assertEqual(code, 2)
        self.assertIn("--check-period - без версии", err)
        with mock.patch("bormotograf.commands.update.run", return_value=0) as update:
            self.assertEqual(run("update", "0.6.0")[0], 0)
        self.assertEqual(update.call_args.args[1], "0.6.0")

    def test_version_and_unknown_command(self):
        code, out, _ = run("--version")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("bormotograf "))
        self.assertEqual(run("speak", "текст")[0], 2)

    def test_asr_for_started_processes(self):
        """--asr команды берут и процессы, которые она запускает; у setup это список того, что скачать."""
        self.assertEqual(parsed("chat", "--asr", "ru")[3], "ru")
        self.assertIsNone(parsed("chat")[3])
        self.assertIsNone(parsed("setup", "--asr", "ru")[3])


class DispatchTest(unittest.TestCase):
    def test_same_names_in_helper_and_python(self):
        """Имена, которые знают обе стороны, пока команды не перенесены (#236)."""
        cases = (("agents", "--install-mcp", mcpsetup.AGENTS), ("setup", "--voice", (*models.VOICES, *models.SILERO_VOICES)),
                 ("chat", "--asr", models.ASR), ("chat", "--mic-gain", handlers.MIC_GAIN))
        for command, option, names in cases:
            for name in names:
                with self.subTest(command=command, option=option, name=name):
                    self.assertEqual(parsed(command, option, name)[0], command)
        for field in report.BUG_FIELDS:
            self.assertEqual(parsed("report", f"--{field}", "x")[1][field], "x")
        for field in report.IDEA_FIELDS:
            self.assertEqual(parsed("report", "--idea", f"--{field}", "x")[1][field], "x")

    def test_every_handler_is_command(self):
        arguments = {"transcribe": ["a.ogg"], "speakers": ["a.txt"], "name": ["a.txt", "А=Б"]}
        for name in handlers.COMMANDS:
            self.assertEqual(parsed(name, *arguments.get(name, []))[0], name)

    def test_entry_waits_for_helper(self):
        """Ctrl+C в Windows получают все процессы окна: точка входа ждёт, пока помощник закончит."""
        process = mock.Mock(wait=mock.Mock(side_effect=[KeyboardInterrupt, KeyboardInterrupt, 7]))
        self.assertEqual(cli._wait(process), 7)

    def test_unexpected_error_is_recorded_by_handler(self):
        request = '{"values": {}, "recorded": "bormo devices"}'
        with mock.patch.object(sys, "argv", ["handlers", "devices", request]), \
                mock.patch.object(handlers, "run", side_effect=ValueError("сбой")), \
                mock.patch("traceback.print_exc"), \
                mock.patch("bormotograf.commands.report.record_error", return_value=None) as record, \
                mock.patch("sys.stderr"), self.assertRaises(SystemExit) as exit_:
            handlers.main()
        self.assertEqual(exit_.exception.code, 1)
        self.assertEqual(record.call_args.args[0], "bormo devices")


if __name__ == "__main__":
    unittest.main()
