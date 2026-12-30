"""bormo chat и live: вывод, конец работы, свой процесс команды."""

import os
import re
import signal
import sys
import unittest

import numpy as np

from bormotograf.system import procs
from tests.bormo import Bormo
from tests.daemon import available, temporary, until
from tests.signals import bursts

OWN = {"BORMO_NO_SERVER": "1"}
SECONDS = 40.0
MIC = bursts(list(np.arange(1.0, SECONDS - 1, 2.0)), SECONDS)
OUT = bursts(list(np.arange(2.0, SECONDS - 1, 4.0)), SECONDS, seed=5)
PHRASE = re.compile(r"\[\d\d:\d\d:\d\d( [^\]]+)?\] фраза \d\.\d\n")


class Listening(unittest.TestCase):
    def listen(self, *args, count=2, **env):
        """Запущенная команда и первые её строки."""
        self.bormo = Bormo(self, MIC, OUT, **env)
        errors = open(self.bormo.tmp / "stderr", "w", encoding="utf-8")
        self.addCleanup(errors.close)
        process = self.bormo.start(*args, stderr=errors)
        return process, [process.stdout.readline() for _ in range(count)]

    def said(self):
        return (self.bormo.tmp / "stderr").read_text(encoding="utf-8")


@unittest.skipUnless(available(), "нет помощника с подменёнными устройствами")
class PhrasesTest(Listening):
    def test_chat(self):
        for env in ({}, OWN):
            with self.subTest(env=env):
                path = temporary(self) / "chat.txt"
                process, lines = self.listen("chat", "--speech-events", "-o", str(path), **env)
                for line in lines:
                    self.assertRegex(line, PHRASE)
                self.assertEqual(path.read_text(encoding="utf-8").splitlines(True)[:2], lines)
                for mark in ("# слушаю: Гарнитура\n", "# речь\n", "# тишина\n"):
                    self.assertIn(mark, self.said())
                self.assertEqual(self.bormo.has_server(), not env)
                process.kill()

    def test_live(self):
        for env in ({}, OWN):
            with self.subTest(env=env):
                process, lines = self.listen("live", "--them", "Иван", count=6, **env)
                self.assertEqual({PHRASE.fullmatch(line)[1] for line in lines}, {" я", " Иван"}, lines)
                self.assertIn("# я: Гарнитура\n", self.said())
                self.assertIn("# Иван: Динамики\n", self.said())
                process.kill()


@unittest.skipUnless(available(), "нет помощника с подменёнными устройствами")
class EndTest(Listening):
    @unittest.skipIf(sys.platform == "win32", "Ctrl+C одному процессу в Windows не послать")
    def test_stopped(self):
        """Ctrl+C и TERM - обычный конец; микрофон свободен."""
        for number, env in ((signal.SIGINT, {}), (signal.SIGTERM, OWN)):
            with self.subTest(number=number):
                process, _ = self.listen("chat", count=1, **env)
                process.send_signal(number)
                self.assertEqual(process.wait(10), 0)
                until(lambda: not [line for line in self.bormo.helpers() if " capture " in line], 15,
                      self.bormo.helpers)
                self.assertNotIn("Traceback", self.said())

    def test_killed_leaves_nothing(self):
        process, _ = self.listen("live", count=1, **OWN)
        process.kill()
        self.bormo.assert_nothing_left()

    def test_reader_gone(self):
        """Вывод никто не читает: команда кончается, а не слушает микрофон дальше."""
        process, _ = self.listen("chat", count=1)
        process.stdout.close()
        self.assertEqual(process.wait(20), 1)
        self.assertIn("вывод фраз закрыт", self.said())

    def test_own_process_fallen(self):
        process, _ = self.listen("chat", count=1, **OWN)
        (own,) = [pid for pid, *_, line in procs.processes() if " serve " in line and str(self.bormo.tmp) in line]
        os.kill(own, signal.SIGTERM if sys.platform == "win32" else signal.SIGKILL)
        self.assertEqual(process.wait(20), 1)
        self.assertIn("свой процесс команды пропал", self.said())


if __name__ == "__main__":
    unittest.main()
