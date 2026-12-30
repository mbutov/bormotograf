"""bormo say: с общим фоновым процессом и со своим."""

import signal
import sys
import unittest
import wave

from tests import fakemodels
from tests.bormo import Bormo
from tests.daemon import available, until

OWN = {"BORMO_NO_SERVER": "1"}


def samples(text):
    """Сколько отсчётов у подменного синтеза этого текста."""
    return int(fakemodels.S_PER_LETTER * len(text) * fakemodels.RATE)


@unittest.skipUnless(available(), "нет помощника с подменёнными устройствами")
class SayTest(unittest.TestCase):
    def setUp(self):
        self.bormo = Bormo(self)

    def test_words_and_stdin(self):
        self.assertEqual(self.bormo.ok("say", "привет", "мир"), "")
        self.assertEqual(self.bormo.played(), samples("привет мир"))
        self.assertTrue(self.bormo.has_server())
        self.bormo.ok("say", stdin="из канала")
        self.assertEqual(self.bormo.played(), samples("привет мир") + samples("из канала"))

    def test_output_from_key_and_variable(self):
        """Выход - из ключа и переменной команды: у фонового процесса окружение своё."""
        self.bormo.ok("serve")
        self.bormo.ok("say", "раз", BORMO_SPEAKER="hdmi")
        self.assertEqual((self.bormo.played("hdmi"), self.bormo.played()), (samples("раз"), 0))
        self.bormo.ok("say", "--speaker", "динамики", "раз", BORMO_SPEAKER="hdmi")
        self.assertEqual(self.bormo.played(), samples("раз"))

    def test_refused(self):
        done = self.bormo("say", "ошибка")
        self.assertEqual(done.returncode, 1)
        self.assertIn("нет такого слова", done.stderr)
        self.assertEqual(self.bormo.played(), 0)

    def test_checked_before_daemon(self):
        """Ошибки в просьбе и пустой текст - сразу, фоновый процесс для них не запускается."""
        for args, said in ((("-o", "ответ.txt", "текст"), "-o: файл звука"),
                           (("-o", "нет-такого/ответ.ogg", "текст"), "-o: нет каталога"),
                           (("--engine", "piper", "--voice", "xenia", "текст"), "--engine silero")):
            done = self.bormo("say", *args)
            self.assertEqual(done.returncode, 1, args)
            self.assertIn(said, done.stderr)
        self.assertEqual(self.bormo.ok("say", "-n", "Встреча 4 декабря"), "Встреча четвёртого декабря\n")
        self.assertIn("нечего произносить", self.bormo("say", "\U0001F44D").stderr)
        self.assertFalse(self.bormo.has_server())

    def test_file(self):
        for env in ({}, OWN):
            path = self.bormo.tmp / f"ответ{len(env)}.wav"
            self.bormo.ok("say", "-o", str(path), "привет", **env)
            with wave.open(str(path)) as sound:
                self.assertEqual(sound.getnframes(), samples("привет"))
        self.assertEqual(self.bormo.played(), 0)

    def test_microphone_not_muted_is_told(self):
        """Микрофон не выключился - строка для агента в stdout (#141)."""
        for env in ({}, OWN):
            self.bormo.devices.control("mic", muted=False, fail=["mute"])
            self.assertIn("внимание: ", self.bormo.ok("say", "--mute-mic", "раз", **env))
        self.bormo.devices.control("mic", muted=False)
        self.assertEqual(self.bormo.ok("say", "--mute-mic", "раз"), "")
        self.assertEqual(self.bormo.devices.controls("mic")["done"], ["muted", "mute", "unmute"])


@unittest.skipUnless(available(), "нет помощника с подменёнными устройствами")
class OwnProcessTest(unittest.TestCase):
    """BORMO_NO_SERVER: процесс у команды свой, вместе с ней и пропадает."""

    def setUp(self):
        self.bormo = Bormo(self, **OWN)

    def test_nothing_left(self):
        self.bormo.ok("say", "привет")
        self.assertEqual(self.bormo.played(), samples("привет"))
        self.bormo.assert_nothing_left(1)
        self.assertEqual(list((self.bormo.home / "playing").glob("[nq]*.*")), [])

    def test_two_answers_in_turn(self):
        """Два ответа разом звучат по очереди, а не вместе."""
        first = self.bormo.start("say", "а" * 40)  # 2 с
        until(lambda: list((self.bormo.home / "playing").glob("now.*")), 30, self.bormo.helpers)
        self.bormo.ok("say", "б" * 10)
        self.assertEqual(first.wait(10), 0)
        log = (self.bormo.home / "playing" / "log").read_text(encoding="utf-8").splitlines()
        (_, ended), (began, _) = (map(float, line.split()) for line in log)
        self.assertGreaterEqual(began, ended - 0.05)

    def test_killed_command(self):
        process = self.bormo.start("say", "а" * 1000)
        until(lambda: list((self.bormo.home / "playing").glob("now.*")), 30, self.bormo.helpers)
        process.kill()
        self.bormo.assert_nothing_left()

    def test_broken_model_is_told(self):
        done = self.bormo("say", "сломайся")
        self.assertEqual(done.returncode, 1)
        self.assertIn("модель сломалась", done.stderr)

    @unittest.skipIf(sys.platform == "win32", "Ctrl+C одному процессу в Windows не послать")
    def test_interrupted_by_user(self):
        process = self.bormo.start("say", "а" * 1000)
        until(lambda: list((self.bormo.home / "playing").glob("now.*")), 30, self.bormo.helpers)
        process.send_signal(signal.SIGINT)
        self.assertNotEqual(process.wait(10), 0)
        self.bormo.assert_nothing_left()


if __name__ == "__main__":
    unittest.main()
