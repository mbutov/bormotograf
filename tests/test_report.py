"""Обратная связь (#166): журнал ошибок, отчёт без личного, форма задачи."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from bormotograf import cli, report


class ReportCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        patcher = mock.patch.dict(os.environ, {"BORMO_MODELS": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)


class CommandLineTest(unittest.TestCase):
    def test_no_text_names_or_paths(self):
        self.assertEqual(report.command_line(["say", "секретный", "текст", "--voice", "dmitri", "--speed", "1.2"]),
                         "bormo say <текст> <текст> --voice <...> --speed 1.2")
        self.assertEqual(report.command_line(["transcribe", "--asr", "ru", "/home/u/собеседование Иванова.mp3"]),
                         "bormo transcribe --asr ru <файл .mp3>")
        self.assertEqual(report.command_line(["chat", "--voice", "Иванов Иван", "--typing", "--ssh=user@laptop"]),
                         "bormo chat --voice <...> --typing --ssh=<...>")


class RedactTest(unittest.TestCase):
    def test_home_hosts_and_phrase_text(self):
        home = str(Path.home())
        text = (f'File "{home}/.local/share/uv/tools/bormotograf/x.py", line 1\n'
                "# ssh laptop: connection refused\n"
                "ssh: connect to user@192.168.1.5 failed\n"
                "# hub: out: фраза 3 отдана 1 подписчикам: {None: 'привет, это секрет'}\n"
                "# hub: mic: фраза 4 - слова агента, отброшена: я предлагаю\n")
        clean = report.redact(text)
        self.assertNotIn(home, clean)
        self.assertIn('"~/.local/share', clean)
        self.assertIn("# ssh <host>:", clean)
        self.assertIn("<host> failed", clean)
        self.assertNotIn("секрет", clean)
        self.assertNotIn("предлагаю", clean)
        self.assertIn("подписчикам: <текст>", clean)


class ErrorsLogTest(ReportCase):
    def crash(self, error):
        err = io.StringIO()
        with mock.patch.object(cli, "_main", side_effect=error), mock.patch("sys.argv", ["bormo", "say", "тайна"]), \
                redirect_stderr(err), self.assertRaises(SystemExit) as exit_:
            cli.main()
        return exit_.exception.code, err.getvalue()

    def test_unexpected_error_recorded(self):
        code, said = self.crash(RuntimeError("сломалось"))
        self.assertEqual(code, 1)
        self.assertIn("RuntimeError: сломалось", said)  # трассировка - и в терминал
        self.assertIn("bormo report", said)
        (entry,) = [json.loads(line) for line in (self.home / "errors.log").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(entry["command"], "bormo say <текст>")
        self.assertIn("RuntimeError: сломалось", entry["traceback"])
        self.assertNotIn("тайна", json.dumps(entry, ensure_ascii=False))

    def test_user_message_not_recorded(self):
        code, _ = self.crash(SystemExit("нет такого голоса"))
        self.assertEqual(code, "нет такого голоса")
        self.assertFalse((self.home / "errors.log").exists())

    def test_keeps_last(self):
        for i in range(report.ERRORS_KEEP + 5):
            report.record_error(["devices"], ValueError(f"ошибка {i}"))
        entries = report._errors()
        self.assertEqual(len(entries), report.ERRORS_KEEP)
        self.assertIn(f"ошибка {report.ERRORS_KEEP + 4}", entries[-1]["traceback"])


class BuildTest(ReportCase):
    def test_report_sections_without_private(self):
        (self.home / "voices").mkdir()
        (self.home / "voices" / "reference.json").write_text('{"Иванов": [[0.1]]}', encoding="utf-8")
        (self.home / "server.log").write_text("# hub: out: фраза 1 отдана 1 подписчикам: {None: 'секрет'}\n",
                                              encoding="utf-8")
        report.record_error(["transcribe", "встреча.mp3"], OSError("диск"))
        with mock.patch.object(report, "_devices", lambda: print("Входы (--mic):\n  Гарнитура")), \
                mock.patch("bormotograf.server.status", lambda: print("фоновый процесс не запущен")), \
                mock.patch.object(report, "_models", return_value="* распознавание ru-en: есть в кэше HF"):
            text = report.build()
        for section in ("## Версии", "## Фоновый процесс", "## Устройства", "## Модели", "## Последние ошибки (1)",
                        "## Журнал фонового процесса"):
            self.assertIn(section, text)
        self.assertIn("Гарнитура", text)
        self.assertIn("bormo transcribe <файл .mp3>", text)
        self.assertNotIn("секрет", text)
        self.assertNotIn("Иванов", text)

    def test_run_writes_file_and_prints_form(self):
        out = io.StringIO()
        with mock.patch.object(report, "build", return_value="# Отчёт bormo\n"), redirect_stdout(out):
            self.assertEqual(report.run(str(self.home / "r.md")), 0)
        self.assertEqual((self.home / "r.md").read_text(encoding="utf-8"), "# Отчёт bormo\n")
        self.assertIn("issues/new?template=bug.yml", out.getvalue())
        with redirect_stdout(io.StringIO()) as idea:
            report.run(idea=True)
        self.assertIn("template=enhancement.yml", idea.getvalue())


if __name__ == "__main__":
    unittest.main()
