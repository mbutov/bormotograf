"""Справка командной строки и man-страница (#171)."""

import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bormotograf import cli, clihelp

DOCS = Path(__file__).resolve().parents[1] / "docs" / "index.md"


def _parser():
    return cli.build_parser()


def _commands(parser):
    return clihelp.subparsers(parser).choices


class HelpTest(unittest.TestCase):
    def test_every_command_described(self):
        """Команда без описания или описание без команды - ошибка при правке."""
        self.assertEqual(set(_commands(_parser())), set(clihelp.COMMANDS))

    def test_every_argument_has_help_and_russian_metavar(self):
        for name, sub in _commands(_parser()).items():
            for action in sub._actions:
                if isinstance(action, clihelp.argparse._HelpAction):
                    continue
                with self.subTest(command=name, argument=action.dest):
                    self.assertTrue(action.help, "нет пояснения")
                    takes_value = action.nargs != 0 and not action.choices
                    if takes_value:  # без metavar argparse показал бы имя переменной: OUT, NUM_SPEAKERS
                        self.assertTrue(action.metavar, "нет заглушки значения")

    def test_every_option_in_docs(self):
        """Ключ, которого нет в документации, - забыли описать."""
        text = DOCS.read_text(encoding="utf-8")
        for name, sub in _commands(_parser()).items():
            for action in sub._actions:
                options = [o for o in action.option_strings if o not in ("-h", "--help")]
                if options:
                    with self.subTest(command=name, option=options[-1]):
                        self.assertTrue(any(o in text for o in options))

    def test_docs_anchors_exist(self):
        text = DOCS.read_text(encoding="utf-8")
        for name, command in clihelp.COMMANDS.items():
            with self.subTest(command=name):
                self.assertIn(f'<a id="{command.anchor}"></a>', text)

    def test_help_in_russian(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            _parser().parse_args(["say", "--help"])
        text = out.getvalue()
        self.assertTrue(text.startswith("использование: bormo say"))
        self.assertIn("ключи:", text)
        self.assertIn("примеры:", text)
        self.assertIn(f"{clihelp.DOCS}#say", text)
        self.assertNotIn("usage", text)
        self.assertNotIn("options", text)

    def test_errors_in_russian(self):
        for argv, expected in ((["frob"], "нет такой команды: frob"),
                               (["say", "--engine", "foo"], "--engine: нет такого значения: 'foo'"),
                               (["transcribe"], "не хватает аргументов: ФАЙЛ"),
                               (["chat", "--bogus"], "неизвестные аргументы: --bogus"),
                               (["say", "--dry-run", "-1,5%"], "текст с минусом в начале - после --")):
            err = io.StringIO()
            with self.subTest(argv=argv), contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
                _parser().parse_args(argv)
            self.assertIn(expected, err.getvalue())
            self.assertIn("ошибка", err.getvalue())

    def test_top_help_lists_groups(self):
        text = _parser().format_help()
        for group, names in clihelp.GROUPS:
            self.assertIn(group, text)
            for name in names:
                self.assertIn(f"    {name} ", text)
        self.assertIn("BORMO_MIC", text)


class ManTest(unittest.TestCase):
    def test_render(self):
        page = clihelp.render(_parser(), "1.2.3")
        self.assertEqual(clihelp.installed_version_text(page), "1.2.3")
        for name in clihelp.COMMANDS:
            self.assertIn(f"\n.SS {name}\n", page)
        self.assertIn("\\-\\-mute\\-mic", page)  # дефисы ключей - ASCII, а не типографские
        body = [line for line in page.splitlines()[1:] if line.startswith((".", "'"))]
        allowed = (".TH", ".SH", ".SS", ".PP", ".TP", ".RS", ".RE", ".nf", ".fi", ".B", ".I", ".nh", ".ad",
                   ".ds", ".nr")
        self.assertEqual([line for line in body if not line.startswith(allowed)], [])

    @unittest.skipUnless(shutil.which("groff"), "нет groff")
    def test_groff_no_warnings(self):
        page = clihelp.render(_parser(), "1.2.3")
        done = subprocess.run(["groff", "-man", "-Tutf8", "-ww", "-z", "-k"], input=page.encode(),
                              capture_output=True, check=False)
        self.assertEqual(done.stderr.decode(errors="replace"), "")

    def test_man_path_next_to_program(self):
        with tempfile.TemporaryDirectory() as tmp:
            program = Path(tmp) / "tools" / "bin" / "bormo"
            program.parent.mkdir(parents=True)
            program.write_text("")
            with mock.patch.object(sys, "argv", [str(program)]), mock.patch.object(sys, "platform", "linux"):
                expected = Path(os.path.abspath(Path(tmp) / "tools")) / "share" / "man" / "man1" / "bormo.1"
                self.assertEqual(clihelp.man_path(), expected)
        # sys.argv тестов cli.main(): программы "bormo" в текущем каталоге нет - страницу не класть
        with mock.patch.object(sys, "argv", ["bormo", "say"]), mock.patch.object(sys, "platform", "linux"), \
                mock.patch.object(clihelp.Path, "is_file", return_value=False):
            self.assertIsNone(clihelp.man_path())
        with mock.patch.object(sys, "argv", ["/usr/lib/python3/runner.py"]), mock.patch.object(sys, "platform", "linux"):
            self.assertIsNone(clihelp.man_path())  # не программа bormo: тесты, python -m
        with mock.patch.object(sys, "argv", ["C:/x/Scripts/bormo"]), mock.patch.object(sys, "platform", "win32"):
            self.assertIsNone(clihelp.man_path())

    def test_install_rewrites_only_other_version(self):
        parser = _parser()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "share" / "man" / "man1" / "bormo.1"
            self.assertEqual(clihelp.install(parser, "1.0.0", path), path)
            self.assertEqual(clihelp.installed_version(path), "1.0.0")
            os.utime(path, (1, 1))
            clihelp.install(parser, "1.0.0", path)
            self.assertEqual(path.stat().st_mtime, 1)  # та же версия - не переписана
            clihelp.install(parser, "1.1.0", path)
            self.assertEqual(clihelp.installed_version(path), "1.1.0")
            self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ["bormo.1"])  # без временных

    def test_refresh_ignores_errors(self):
        with mock.patch.object(clihelp, "install", side_effect=PermissionError("нет прав")):
            clihelp.refresh(_parser(), "1.0.0")

    def test_plain_has_every_command(self):
        text = clihelp.plain(_parser())
        for name in clihelp.COMMANDS:
            self.assertIn(f"использование: bormo {name}", text)

    def test_man_roff_command(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(clihelp.show_man(_parser(), "1.2.3", roff=True), 0)
        self.assertTrue(out.getvalue().startswith('.\\" bormo 1.2.3:'))


if __name__ == "__main__":
    unittest.main()
