"""Командная строка: ключи разбирает помощник, команды - без звука и моделей."""

import unittest
from unittest import mock

from commandline import run
from fakeprograms import Machine
from hubserver import HubServer, catalog, hub, web

from bormotograf import cli
from bormotograf.core import helper


class ErrorMessagesTest(unittest.TestCase):
    """Ошибки входа и сети - сообщением и кодом, а не трассировкой или "сказано" (#145)."""

    def test_speed_must_be_positive(self):
        for speed in ("0", "-1", "abc"):
            code, _, err = run("say", "--speed", speed, "текст")
            self.assertEqual(code, 2, speed)
            self.assertIn("--speed", err)

@unittest.skipUnless(helper.path(), "нет помощника bormotograf")
class SetupTest(unittest.TestCase):
    """bormo setup (#127): что скачать по ключам, проверяет сам помощник (setup.rs)."""

    def setUp(self):
        self.machine = Machine(self)
        self.machine.env["HF_HUB_CACHE"] = str(self.machine.home / "hf")

    def test_downloads(self):
        name = "vad.onnx"
        with HubServer({name: b"weights"}) as server:
            known = catalog(self.machine.home / "catalog.json", vad=web(server.url, name, b"weights"),
                            asr={"ru-en": {"hub": hub([name], "asr"), "archive": web(server.url, name, b"")}})
            done = self.machine("setup", **known)
        self.assertEqual(server.requests, [name, name])  # распознавание и детектор речи
        self.assertIn("нет голоса dmitri", done.stderr)  # в этом каталоге его нет

    def test_without_network(self):
        with HubServer({}) as server:
            known = catalog(self.machine.home / "catalog.json", asr={
                "ru-en": {"hub": hub(["a.onnx"], "asr"), "archive": web(server.url, "a.tar.bz2", b"")}})
            done = self.machine("setup", **known)
        self.assertEqual(done.returncode, 1)
        self.assertIn("не удалось скачать модели: ", done.stderr)
        self.assertIn("HF_ENDPOINT", done.stderr)

    def test_unknown_voice_rejected(self):
        done = self.machine("setup", "--voice", "никто")
        self.assertEqual(done.returncode, 2)
        self.assertIn("нет такого значения", done.stderr)


class CommandsTest(unittest.TestCase):
    def test_bad_asr_variable_rejected(self):
        code, _, err = run("chat", env={"BORMO_ASR": "large"})
        self.assertEqual(code, 2)
        self.assertIn("BORMO_ASR=large", err)

    def test_update(self):
        code, _, err = run("update", "0.6.0", "--check-period", "1w")
        self.assertEqual(code, 2)
        self.assertIn("--check-period - без версии", err)

    def test_version_and_unknown_command(self):
        code, out, _ = run("--version")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("bormotograf "))
        self.assertEqual(run("speak", "текст")[0], 2)


class EntryTest(unittest.TestCase):
    def test_entry_waits_for_helper(self):
        """Ctrl+C в Windows получают все процессы окна: точка входа ждёт, пока помощник закончит."""
        process = mock.Mock(wait=mock.Mock(side_effect=[KeyboardInterrupt, KeyboardInterrupt, 7]))
        self.assertEqual(cli._wait(process), 7)


if __name__ == "__main__":
    unittest.main()
