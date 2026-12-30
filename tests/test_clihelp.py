"""Справка командной строки и страница bormo(1): то, что печатает команда bormo (#171, #236)."""

import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from commandline import VERSION, bormo

from bormotograf import handlers

DOCS = Path(__file__).resolve().parents[1] / "docs" / "index.md"
SITE = "https://mbutov.github.io/bormotograf/"
OPTION = re.compile(r"^  (?:(-\w), )?(--[\w-]+)", re.M)

IN_HELPER = ("say", "chat", "live", "transcribe", "speakers", "name", "voices", "devices", "check", "serve", "setup",
             "update", "agents", "report", "record", "stop", "help", "man")  # их выполняет сам помощник


def text_of(*argv, **more):
    done = bormo(*argv, **more)
    assert done.returncode == 0, done.stderr
    return done.stdout


def commands():
    return re.findall(r"^    ([a-z]+) {2,}", text_of("--help"), re.M)


class HelpTest(unittest.TestCase):
    def test_every_command_listed(self):
        self.assertEqual(set(commands()), {*handlers.COMMANDS, *IN_HELPER})

    def test_every_option_in_docs(self):
        """Ключ, которого нет в документации, - забыли описать."""
        docs = DOCS.read_text(encoding="utf-8")
        for name in commands():
            for short, option in OPTION.findall(text_of(name, "--help")):
                if option != "--help":
                    with self.subTest(command=name, option=option):
                        self.assertTrue(option in docs or short and short in docs)

    def test_docs_anchors_exist(self):
        docs = DOCS.read_text(encoding="utf-8")
        for name in commands():
            with self.subTest(command=name):
                anchor = re.search(rf"^подробнее: {re.escape(SITE)}#(\S+)$", text_of(name, "--help"), re.M)
                self.assertIn(f'<a id="{anchor[1]}"></a>', docs)

    def test_help_in_russian(self):
        text = text_of("say", "--help")
        self.assertTrue(text.startswith("использование: bormo say"))
        for part in ("аргументы:", "ключи:", "примеры:"):
            self.assertIn(part, text)
        self.assertEqual(text_of("help", "say"), text)
        self.assertEqual(text_of("help"), text_of("--help"))

    def test_width_of_terminal(self):
        for columns, width in (("60", 58), ("200", 78)):
            text = text_of("transcribe", "--help", env={"COLUMNS": columns})
            options = text[text.index("ключи:"):text.index("примеры:")]
            self.assertLessEqual(max(map(len, options.splitlines())), width)

    def test_errors_in_russian(self):
        for argv, usage, expected in (
                ((), "bormo КОМАНДА", "bormo: ошибка: не хватает аргументов: КОМАНДА"),
                (("frob",), "bormo КОМАНДА", "bormo: ошибка: нет такой команды: frob"),
                (("help", "frob"), "bormo КОМАНДА", "bormo: ошибка: нет такой команды: frob"),
                (("say", "--engine", "foo"), "bormo say", "bormo say: ошибка: --engine: нет такого значения: 'foo'"),
                (("transcribe",), "bormo transcribe", "bormo transcribe: ошибка: не хватает аргументов: ФАЙЛ"),
                (("chat", "--bogus"), "bormo chat", "bormo chat: ошибка: неизвестные аргументы: --bogus")):
            with self.subTest(argv=argv):
                done = bormo(*argv)
                self.assertEqual((done.returncode, done.stdout), (2, ""))
                self.assertTrue(done.stderr.startswith(f"использование: {usage}"), done.stderr)
                self.assertIn(expected, done.stderr)


class ManTest(unittest.TestCase):
    def test_source(self):
        page = text_of("man", "--roff")
        self.assertTrue(page.startswith(f'.\\" bormo {VERSION}:'))
        for name in commands():
            self.assertIn(f"\n.SS {name}\n", page)

    @unittest.skipUnless(shutil.which("groff"), "нет groff")
    def test_groff_no_warnings(self):
        done = subprocess.run(["groff", "-man", "-Tutf8", "-ww", "-z", "-k"], input=text_of("man", "--roff").encode(),
                              capture_output=True, check=False)
        self.assertEqual(done.stderr.decode(errors="replace"), "")

    def test_without_terminal(self):
        """Без терминала: исходник страницы, а где man нет - вся справка текстом."""
        self.assertTrue(text_of("man", env={"PATH": ""}).startswith("использование: bormo"))
        for name in commands():
            self.assertIn(f"использование: bormo {name}", text_of("man", env={"PATH": ""}))

    @unittest.skipIf(sys.platform == "win32", "в Windows страницы man нет")
    def test_page_next_to_program(self):
        """Страницу рядом с программой кладёт любая команда, кроме mcp."""
        with tempfile.TemporaryDirectory() as folder:
            program = Path(folder, "bin", "bormo")
            program.parent.mkdir()
            program.touch()
            page = Path(folder, "share", "man", "man1", "bormo.1")
            text_of("mcp", program=program)
            self.assertFalse(page.exists())
            text_of("devices", program=program)
            self.assertTrue(page.read_text(encoding="utf-8").startswith(f'.\\" bormo {VERSION}:'))


if __name__ == "__main__":
    unittest.main()
