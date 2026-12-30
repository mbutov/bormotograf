"""Командная строка: ключи разбирает помощник, команды - без звука и моделей."""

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


class CommandsTest(unittest.TestCase):
    def test_bad_asr_variable_rejected(self):
        code, _, err = run("chat", env={"BORMO_ASR": "large"})
        self.assertEqual(code, 2)
        self.assertIn("BORMO_ASR=large", err)

    def test_record_transcribe(self):
        with mock.patch("bormotograf.commands.record.request_stop", return_value=1) as stop:
            code, _, _ = run("record", "--stop")
        self.assertEqual(code, 1)  # "запись не идёт"
        stop.assert_called_once()
        with mock.patch("bormotograf.voice.transcribe.transcribe") as transcribe, \
                mock.patch("bormotograf.handlers._ensure_readable"):
            run("transcribe", "a.m4a", "b.mp3", "--plain", "--speakers", "--num-speakers", "3")
        self.assertEqual(transcribe.call_args.args[:4], (["a.m4a", "b.mp3"], False, True, 3))

    def test_update(self):
        code, _, err = run("update", "0.6.0", "--check-period", "1w")
        self.assertEqual(code, 2)
        self.assertIn("--check-period - без версии", err)
        with mock.patch("bormotograf.commands.update.run", return_value=0) as update:
            self.assertEqual(run("update", "0.6.0")[0], 0)
        self.assertEqual(update.call_args.args[1], "0.6.0")

    def test_asr_for_started_processes(self):
        """--asr команды берут и процессы, которые она запускает; у setup это список того, что скачать."""
        self.assertEqual(parsed("transcribe", "a.ogg", "--asr", "ru")[3], "ru")
        self.assertIsNone(parsed("transcribe", "a.ogg")[3])
        self.assertIsNone(parsed("setup", "--asr", "ru")[3])


    def test_version_and_unknown_command(self):
        code, out, _ = run("--version")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("bormotograf "))
        self.assertEqual(run("speak", "текст")[0], 2)


class DispatchTest(unittest.TestCase):
    def test_same_names_in_helper_and_python(self):
        """Имена, которые знают обе стороны, пока команды не перенесены (#236)."""
        cases = (("agents", "--install-mcp", mcpsetup.AGENTS), ("setup", "--voice", (*models.VOICES, *models.SILERO_VOICES)),
                 ("setup", "--asr", models.ASR))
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
        request = '{"values": {}, "recorded": "bormo stop"}'
        with mock.patch.object(sys, "argv", ["handlers", "stop", request]), \
                mock.patch.object(handlers, "run", side_effect=ValueError("сбой")), \
                mock.patch("traceback.print_exc"), \
                mock.patch("bormotograf.commands.report.record_error", return_value=None) as record, \
                mock.patch("sys.stderr"), self.assertRaises(SystemExit) as exit_:
            handlers.main()
        self.assertEqual(exit_.exception.code, 1)
        self.assertEqual(record.call_args.args[0], "bormo stop")


if __name__ == "__main__":
    unittest.main()
