"""Обратная связь (#166): журнал ошибок, отчёт без личного, форма задачи."""

import io
import json
import os
import tempfile
import unittest
import urllib.parse
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from bormotograf import cli
from bormotograf.commands import report

# cli.main в Windows переводит потоки в UTF-8, а у StringIO тестов нет reconfigure
CONSOLE_AS_IS = mock.patch.object(cli, "_utf8_console")


class ReportCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        # без проверки новой версии: её поток пишет update.json в каталог, который тест удаляет
        patcher = mock.patch.dict(os.environ, {"BORMO_MODELS": str(self.home), "BORMO_NO_UPDATE_CHECK": "1"})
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

    def test_url_credentials(self):
        clean = report.redact("зеркало https://ivan:pa55word@mirror.example.org/hf недоступно\n")
        self.assertNotIn("ivan", clean)
        self.assertNotIn("pa55word", clean)
        self.assertIn("https://<...>@<host>/hf", clean)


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
        text = self.build()
        for section in ("## Версии", "## Фоновый процесс", "## Устройства", "## Модели", "## Последние ошибки (1)",
                        "## Журнал фонового процесса"):
            self.assertIn(section, text)
        self.assertIn("Гарнитура", text)
        self.assertIn("bormo transcribe <файл .mp3>", text)
        self.assertNotIn("секрет", text)
        self.assertNotIn("Иванов", text)
        self.assertIn("## Подключения к агентам\n\nскилл: ~/.agents/skills/bormo, версия 0.15.0\n", text)

    def build(self):
        """Отчёт без настоящих устройств, фонового процесса, моделей и агентов этой машины."""
        with mock.patch.object(report, "_devices", lambda: print("Входы (--mic):\n  Гарнитура")), \
                mock.patch("bormotograf.client.server.status", lambda: print("фоновый процесс не запущен")), \
                mock.patch.object(report, "_models", return_value="* распознавание ru-en: есть в кэше HF"), \
                mock.patch.object(report, "_agents", lambda: print("скилл: ~/.agents/skills/bormo, версия 0.15.0")):
            return report.build()

    def variables(self, env):
        """Раздел "Переменные" отчёта при таком окружении (BORMO_* и HF_* снаружи теста убраны)."""
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("BORMO_", "HF_"))}
        with mock.patch.dict(os.environ, {**clean, "BORMO_MODELS": str(self.home), **env}, clear=True):
            text = self.build()
        return text.split("## Переменные\n\n", 1)[1].split("\n## ", 1)[0]

    def test_variables_allowlist(self):
        section = self.variables({
            "BORMO_ASR": "ru", "BORMO_MIC_GAIN": "auto", "BORMO_THREADS": "2", "BORMO_NO_SERVER": "1",
            "BORMO_MODELS": str(Path.home() / "модели"), "HF_HUB_OFFLINE": "1",
            "HF_ENDPOINT": "https://ivan:pa55word@mirror.example.org",
            "BORMO_SUPERVISOR": "40123:ключ-сторожа", "BORMO_WORKER_ID": "abc", "BORMO_TEST_MODELS": "1",
            "BORMO_API_TOKEN": "t0ken", "BORMO_SECRET": "s3cret", "HF_TOKEN": "hf_x",
            "BORMO_NEW_SETTING": "/личный/путь",
        })
        for line in ("* BORMO_ASR=ru", "* BORMO_MIC_GAIN=auto", "* BORMO_THREADS=2", "* BORMO_NO_SERVER=1",
                     f"* BORMO_MODELS={os.path.join('~', 'модели')}", "* HF_HUB_OFFLINE=1", "* HF_ENDPOINT=https://<...>@mirror.example.org",
                     "* BORMO_NEW_SETTING задана (значение не показывается)"):
            self.assertIn(line, section.splitlines())
        for leak in ("SUPERVISOR", "40123", "ключ-сторожа", "WORKER_ID", "BORMO_TEST", "TOKEN", "t0ken", "SECRET",
                     "s3cret", "hf_x", "ivan", "pa55word", "/личный/путь"):
            self.assertNotIn(leak, section)

    def test_service_variables_not_even_named(self):
        self.assertEqual(self.variables({"BORMO_SUPERVISOR": "1:k"}), f"* BORMO_MODELS={self.home}\n")

    def test_run_writes_file_and_prints_form(self):
        out = io.StringIO()
        with mock.patch.object(report, "build", return_value="# Отчёт bormo\n"), redirect_stdout(out):
            self.assertEqual(report.run(str(self.home / "r.md")), 0)
        self.assertEqual((self.home / "r.md").read_text(encoding="utf-8"), "# Отчёт bormo\n")
        self.assertIn("issues/new?template=bug.yml", out.getvalue())
        with redirect_stdout(io.StringIO()) as idea:
            report.run(idea=True)
        self.assertIn("template=enhancement.yml", idea.getvalue())

    def form(self, *argv):
        """Поля формы задачи из ссылки, которую печатает bormo report с этими ключами."""
        out = io.StringIO()
        with mock.patch.object(report, "build", return_value="# Отчёт bormo\n"), CONSOLE_AS_IS, \
                mock.patch("sys.argv", ["bormo", "report", "-o", str(self.home / "r.md"), *argv]), \
                redirect_stdout(out), self.assertRaises(SystemExit) as exit_:
            cli.main()
        self.assertEqual(exit_.exception.code, 0)
        url = next(word for word in out.getvalue().split() if word.startswith(report.REPO))
        return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))

    def test_agent_fills_form(self):
        """Агент заполняет форму сам: пользователю остаётся проверить и отправить (#227)."""
        bug = self.form("--title", "live молчит", "--what=-o не помог", "--steps", "")
        self.assertEqual(bug["template"], "bug.yml")
        self.assertEqual(bug["title"], "live молчит")
        self.assertEqual(bug["what"], "-o не помог")
        self.assertNotIn("steps", bug)
        self.assertIn("bormotograf", bug["environment"])
        idea = self.form("--idea", "--goal", "звонки в Telegram", "--proposal", "ключ --ssh")
        self.assertEqual((idea["template"], idea["goal"], idea["idea"]),
                         ("enhancement.yml", "звонки в Telegram", "ключ --ssh"))

    def test_fields_of_other_form_rejected(self):
        for argv in (["--idea", "--what", "x"], ["--goal", "x"]):
            with mock.patch("sys.argv", ["bormo", "report", *argv]), CONSOLE_AS_IS, redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as exit_:
                cli.main()
            self.assertEqual(exit_.exception.code, 2, argv)

    def test_long_fields_cut_to_url_limit(self):
        """Длинный текст обрезается под длину адреса, с отметкой; что не влезло совсем - выпадает."""
        url, cut = report.issue_url("enhancement", {"title": "заголовок", "goal": "слово " * 3000, "now": "сейчас"})
        self.assertLessEqual(len(url), report.URL_MAX)
        self.assertEqual(cut, ["goal", "now"])
        fields = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        self.assertEqual(fields["title"], "заголовок")
        self.assertTrue(fields["goal"].endswith(report.TRIM_MARK))
        self.assertNotIn("now", fields)
        self.assertEqual(report.issue_url("bug", {"title": "коротко"})[1], [])


if __name__ == "__main__":
    unittest.main()
