"""bormo chat и live: вывод, конец работы, свой процесс команды."""

import os
import re
import signal
import sys
import time
import unittest

import numpy as np

from tests import fakemodels
from tests.bormo import Bormo
from tests.daemon import available, temporary, until
from tests.signals import bursts

OWN = {"BORMO_NO_SERVER": "1"}
SECONDS = 40.0
MIC = bursts(list(np.arange(1.0, SECONDS - 1, 2.0)), SECONDS)
OUT = bursts(list(np.arange(2.0, SECONDS - 1, 4.0)), SECONDS, seed=5)
PHRASE = re.compile(r"\[\d\d:\d\d:\d\d( [^\]]+)?\] фраза \d\.\d\n")


class Listening(unittest.TestCase):
    mic = MIC

    def listen(self, *args, count=2, **env):
        """Запущенная команда и первые её строки."""
        self.bormo = Bormo(self, self.mic, OUT, **env)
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
                process, lines = self.listen("chat", "--pause", "0", "--speech-events", "-o", str(path), **env)
                for line in lines:
                    self.assertRegex(line, PHRASE)
                self.assertEqual(path.read_text(encoding="utf-8").splitlines(True)[:2], lines)
                for mark in ("# слушаю: Гарнитура\n", "# речь\n", "# тишина\n"):
                    self.assertIn(mark, self.said())
                self.assertEqual(self.bormo.has_server(), not env)
                process.kill()

    def test_whole_thought(self):
        """Фразы с короткой паузой между ними - одной строкой, с временем первой (#282)."""
        starts = [start + part for start in np.arange(1.0, SECONDS - 4, 5.0) for part in (0.0, 1.4)]
        self.mic = bursts(starts, SECONDS)
        _, lines = self.listen("chat", count=3, **{fakemodels.SAID: "Готово."})
        for line in lines[1:]:  # первую мысль команда могла застать на середине
            self.assertRegex(line, r"^\[\d\d:\d\d:\d\d\] Готово\. Готово\.\n$")
        self.assertNotIn("# речь", self.said())

    def test_cut_phrase_continued(self):
        """После фразы без точки в конце chat ждёт продолжения дольше секунды (#294)."""
        starts = [start + part for start in np.arange(1.0, SECONDS - 4, 9.0) for part in (0.0, 2.8)]
        self.mic = bursts(starts, SECONDS)
        _, lines = self.listen("chat", count=3, **{fakemodels.SAID: "сделай так, чтобы"})
        for line in lines[1:]:
            self.assertRegex(line, r"^\[\d\d:\d\d:\d\d\] сделай так, чтобы сделай так, чтобы\n$")

    def test_interrupted_unless_forbidden(self):
        """Агента можно перебить без ключей (#279)."""
        for options, told in (((), "перебил"), (("--no-interrupt",), "")):
            with self.subTest(options=options):
                self.listen("chat", "--pause", "0", *options, count=1)
                said = self.bormo.ok("say", "а" * 100)  # 5 с: фраза придётся и на середину ответа
                self.assertIn(told, said) if told else self.assertEqual(said, "")

    def test_answer_to_old_line(self):
        """say --seen: после учтённой строки была ещё одна - ответ не звучит, строка в его выводе (#292)."""
        self.mic = bursts([6.0, 8.5], SECONDS)  # команда уже слушает
        _, lines = self.listen("chat", count=2, **{fakemodels.SAID: "Готово."})
        said = self.bormo.ok("say", "--seen", lines[0][1:9], "ответ")
        self.assertIn(lines[1], said)
        self.assertEqual(self.bormo.played(), 0)
        began = time.monotonic()
        self.assertEqual(self.bormo.ok("say", "--seen", lines[1][1:9], "ответ"), "")
        self.assertLess(time.monotonic() - began, 5)  # обе строки напечатаны: ждать нечего
        self.assertGreater(self.bormo.played(), 0)
        refused = self.bormo("say", "--seen", "вчера", "ответ")
        self.assertEqual(refused.returncode, 1)
        self.assertIn("ЧЧ:ММ:СС", refused.stderr)

    def test_nod_marked(self):
        """Поддакивание посреди ответа - строка с пометкой (#291)."""
        self.mic = bursts(list(np.arange(3.0, SECONDS - 1, 6.0)), SECONDS)
        process, _ = self.listen("chat", "--pause", "0", count=1, **{fakemodels.SAID: "Угу."})
        self.assertEqual(self.bormo.ok("say", "а" * 200), "")  # 10 с: "угу" придётся не под самый конец
        lines = [process.stdout.readline() for _ in range(3)]
        self.assertTrue(any(re.fullmatch(r"\[\d\d:\d\d:\d\d поверх ответа\] Угу\.\n", line) for line in lines), lines)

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
                process, _ = self.listen("chat", "--pause", "0", count=1, **env)
                process.send_signal(number)
                self.assertEqual(process.wait(10), 0)
                until(lambda: not self.bormo.helpers("capture"), 15, self.bormo.helpers)
                self.assertNotIn("Traceback", self.said())

    @unittest.skipIf(sys.platform == "win32", "TERM процессу в Windows не послать")
    def test_unfinished_thought_printed(self):
        """Остановили посреди мысли: услышанное напечатано."""
        process, _ = self.listen("chat", "--speech-events", count=0)  # паузы короче секунды: мысль не кончается
        until(lambda: self.said().count("# тишина") >= 2, 30, self.said)
        process.send_signal(signal.SIGTERM)
        self.assertEqual(process.wait(10), 0)
        self.assertRegex(process.stdout.read(), r"^\[\d\d:\d\d:\d\d\] фраза \d\.\d( фраза \d\.\d)*\n$")

    def test_killed_leaves_nothing(self):
        process, _ = self.listen("live", count=1, **OWN)
        process.kill()
        self.bormo.assert_nothing_left()

    def test_reader_gone(self):
        """Вывод никто не читает: команда кончается, а не слушает микрофон дальше."""
        process, _ = self.listen("chat", "--pause", "0", count=1)
        process.stdout.close()
        self.assertEqual(process.wait(20), 1)
        self.assertIn("вывод фраз закрыт", self.said())

    def test_own_process_fallen(self):
        process, _ = self.listen("chat", "--pause", "0", count=1, **OWN)
        (own,) = self.bormo.helpers("serve")
        os.kill(own, signal.SIGTERM if sys.platform == "win32" else signal.SIGKILL)
        self.assertEqual(process.wait(20), 1)
        self.assertIn("свой процесс команды пропал", self.said())


if __name__ == "__main__":
    unittest.main()
