"""Обратная связь (#166): журнал ошибок, отчёт без личного, форма задачи."""

import io
import json
import os
import sys
import unittest
import urllib.parse
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from fakeprograms import Machine
from test_agents import shared, skill

from bormotograf import handlers
from bormotograf.core import helper
from tests import fakedevices

REPO = "https://github.com/mbutov/bormotograf/issues/new?"
KEPT = 20  # столько последних ошибок хранит помощник (failure.rs)


@unittest.skipUnless(helper.path(), "нет помощника bormotograf")
class ReportCase(unittest.TestCase):
    def setUp(self):
        self.machine = Machine(self)
        self.home = self.machine.home
        self.models = self.machine.models
        self.log = self.models / "errors.log"

    def errors(self):
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]


class ErrorsLogTest(ReportCase):
    """Команды, которые ещё на Python: их непойманные ошибки записывает помощник."""

    def crash(self, error):
        err = io.StringIO()
        request = json.dumps({"values": {"text": ["тайна"]}, "recorded": "bormo say <текст>"})
        with mock.patch.object(handlers, "run", side_effect=error), \
                mock.patch.dict(os.environ, self.machine.env), \
                mock.patch("sys.argv", ["handlers", "say", request]), \
                redirect_stderr(err), self.assertRaises(SystemExit) as exit_:
            handlers.main()
        return exit_.exception.code, err.getvalue()

    def test_unexpected_error_recorded(self):
        code, said = self.crash(RuntimeError(f"сломалось в {self.home}"))
        self.assertEqual(code, 1)
        self.assertIn("RuntimeError: сломалось", said)  # трассировка - и в терминал
        self.assertIn(f"записана в {self.log}; сообщить разработчику - bormo report", said)
        (entry,) = self.errors()
        self.assertEqual(entry["command"], "bormo say <текст>")
        self.assertIn("RuntimeError: сломалось в ~\n", entry["traceback"])
        self.assertNotIn("тайна", json.dumps(entry, ensure_ascii=False))

    def test_user_message_not_recorded(self):
        code, _ = self.crash(SystemExit("нет такого голоса"))
        self.assertEqual(code, "нет такого голоса")
        self.assertFalse(self.log.exists())

    def test_without_helper_error_is_not_hidden(self):
        with mock.patch.object(helper, "required", side_effect=SystemExit("нет помощника")):
            self.assertIsNone(helper.record_failure("bormo stop", "след"))

    def test_keeps_last(self):
        self.log.write_text("".join(f'{{"command": {number}}}\n' for number in range(KEPT + 5)), encoding="utf-8")
        self.crash(RuntimeError("последняя"))
        self.assertEqual([entry["command"] for entry in self.errors()], [*range(6, KEPT + 5), "bormo say <текст>"])


class BuildTest(ReportCase):
    def report(self, *argv, **env):
        """(отчёт, stdout) команды bormo report."""
        path = self.home / "r.md"
        out = "\n".join(self.machine.lines("report", "-o", str(path), *argv, **env))
        return path.read_text(encoding="utf-8"), out

    def section(self, text, title):
        return text.split(f"## {title}\n\n", 1)[1].split("\n\n## ", 1)[0]

    def test_sections_without_private(self):
        self.machine.write(self.models / "voices" / "reference.json", '{"Иванов": [[0.1]]}')
        self.machine.write(self.models / "server.log", "# старый вид: подписчикам: {None: 'секрет'}\n"
                                                       "# новый: текст фразы: [\"тайна\"]\n"
                                                       f"File \"{self.home}/x.py\"\n")
        self.machine.write(shared(".agents"), skill("0.15.0"))
        failed = {"time": "2026-01-01T00:00:00", "version": "0.15.0", "platform": "Linux",
                  "command": "bormo transcribe <файл .mp3>", "traceback": "...\nOSError: диск\n"}
        self.log.write_text(json.dumps(failed, ensure_ascii=False) + "\n", encoding="utf-8")
        text, out = self.report()
        for title in ("Версии", "Фоновый процесс", "Устройства", "Модели", "Последние ошибки (1)",
                      "Журнал фонового процесса (последние 200 строк)"):
            self.assertTrue(self.section(text, title).strip(), title)
        self.assertIn("* bormotograf 1.2.3\n", text)
        self.assertIn("bormo transcribe <файл .mp3>\n\nbormotograf 0.15.0, Linux", text)
        for private in ("секрет", "тайна", "Иванов", str(self.home)):
            self.assertNotIn(private, text)
        self.assertIn("* voices/ в каталоге bormotograf (не показывается)", text)
        place = Path("~", ".agents", "skills", "bormo")
        self.assertIn(f"скилл: {place}, версия 0.15.0\n", self.section(text, "Подключения к агентам"))
        self.assertIn("просмотрите его", out)
        self.assertIn("OSError: диск", self.form(out)["environment"])

    @unittest.skipUnless(helper.path() and fakedevices.supported([str(helper.path())]), "нет подменных устройств")
    def test_devices_listed(self):
        devices = fakedevices.FakeDevices([("hdmi", "HDMI")], [("mic", "Гарнитура")]).write()
        self.addCleanup(devices.cleanup)
        listed = self.section(self.report(**devices.env)[0], "Устройства")
        self.assertIn("Гарнитура", listed)
        self.assertIn("HDMI", listed)

    def test_variables(self):
        text, _ = self.report(BORMO_ASR="ru", HF_ENDPOINT="https://ivan:pa55word@mirror.example.org",
                              BORMO_API_TOKEN="t0ken", BORMO_SUPERVISOR="1:k", HF_TOKEN="hf_x")
        lines = self.section(text, "Переменные").splitlines()
        self.assertIn("* BORMO_ASR=ru", lines)
        self.assertIn(f"* BORMO_MODELS={Path('~', 'm')}", lines)
        self.assertIn("* HF_ENDPOINT=https://<...>@mirror.example.org", lines)
        for leak in ("pa55word", "t0ken", "API_TOKEN", "SUPERVISOR", "hf_x", "BORMO_ENTRY"):
            self.assertNotIn(leak, text)

    def test_usual_place(self):
        out = self.machine.lines("report")
        (path,) = (self.models / "reports").glob("report-*.md")
        self.assertEqual(out[0], f"отчёт: {path}")

    def test_unwritable_place_is_told(self):
        done = self.machine("report", "-o", str(self.home))
        self.assertEqual(done.returncode, 1)
        self.assertIn("не записать отчёт в ", done.stderr)

    def form(self, out):
        """Поля формы задачи из ссылки, которую напечатала команда."""
        url = next(word for word in out.split() if word.startswith(REPO))
        return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))

    def test_agent_fills_form(self):
        """Агент заполняет форму сам: пользователю остаётся проверить и отправить (#227)."""
        bug = self.form(self.report("--title", "live молчит", "--what=-o не помог", "--steps", "")[1])
        self.assertEqual((bug["template"], bug["title"], bug["what"]), ("bug.yml", "live молчит", "-o не помог"))
        self.assertNotIn("steps", bug)
        self.assertIn("bormotograf 1.2.3", bug["environment"])
        idea = self.form("\n".join(self.machine.lines("report", "--idea", "--goal", "звонки в Telegram", "--proposal",
                                                      "ключ --ssh")))
        self.assertEqual((idea["template"], idea["goal"], idea["idea"]),
                         ("enhancement.yml", "звонки в Telegram", "ключ --ssh"))
        self.assertFalse((self.models / "reports").exists())  # к улучшению отчёт не нужен

    def test_fields_of_other_form_rejected(self):
        for argv in (["--idea", "--what", "x"], ["--goal", "x"]):
            self.assertEqual(self.machine("report", *argv).returncode, 2, argv)

    def test_long_text_cut(self):
        done = self.machine("report", "--idea", "--title", "заголовок", "--goal", "слово " * 3000, "--now", "сейчас")
        self.assertIn("обрезано: goal, now - допишите в форме", done.stderr)
        fields = self.form(done.stdout)
        self.assertEqual(fields["title"], "заголовок")
        self.assertTrue(fields["goal"].endswith("\n..."))
        self.assertNotIn("now", fields)

    @unittest.skipUnless(sys.platform.startswith("linux"), "браузер подменяется только через xdg-open")
    def test_open(self):
        done = self.machine("report", "--idea", "--open")
        self.assertIn("браузер не открылся", done.stderr)
        self.machine.add("xdg-open")
        done = self.machine("report", "--idea", "--open")
        self.assertNotIn("браузер", done.stderr)
        ((url,),) = self.machine.calls("xdg-open")
        self.assertTrue(url.startswith(REPO), url)


if __name__ == "__main__":
    unittest.main()
