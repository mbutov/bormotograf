"""Клиент фонового процесса для команд, которые ещё на Python: запрос, звук для записи, загрузка моделей.

Запуск, смена версии и остановка - test_daemon.py, сам процесс - test_serve.py и test_hub.py.
"""
import io
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from bormotograf.client import server
from bormotograf.client.server import Relay, _call
from tests.bormo import Bormo
from tests.daemon import available, until
from tests.signals import bursts


@unittest.skipUnless(available(), "нет помощника с подменёнными устройствами")
class RequestTest(unittest.TestCase):
    def setUp(self):
        self.bormo = Bormo(self, bursts([1.0], 5.0))
        for patcher in (mock.patch.dict(os.environ, self.bormo.env), mock.patch.object(server, "_gave_up", False)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_answer_and_refusal(self):
        self.assertEqual(server.status(), "фоновый процесс не запущен")
        self.assertIsNone(server.ask(cmd="say", text="раз"))  # отвечает без value: он только прозвучал
        self.assertGreater(self.bormo.played(), 0)
        self.assertIn(f"фоновый процесс {self.bormo.server['pid']}, ", server.status())
        with self.assertRaises(SystemExit) as refused:
            server.ask(cmd="say", text="ошибка")
        self.assertIn("нет такого слова", str(refused.exception))
        self.assertTrue(server.stop())
        self.assertTrue(server.stop())
        self.bormo.assert_nothing_left(1)

    def test_sound_held_for_recording(self):
        paths, connection = server.hold(sources=["mic", "out"])
        with connection:
            self.assertEqual({kind: Path(path).is_dir() for kind, path in paths.items()}, {"mic": True, "out": True})
        until(lambda: not any(" capture " in line for line in self.bormo.helpers()), 15, self.bormo.helpers)

    def test_no_daemon_wanted(self):
        with mock.patch.dict(os.environ, {"BORMO_NO_SERVER": "1"}):
            self.assertIsNone(server.ask(cmd="say", text="раз"))
            self.assertIsNone(server.hold(sources=["mic"]))
        self.assertFalse(self.bormo.has_server())


class RelayTest(unittest.TestCase):
    """Клиент, пока ждёт фоновый процесс, показывает из его журнала загрузку моделей."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name) / "server.log"
        self.log.write_text("скачиваю старое - до запроса\n", encoding="utf-8")
        self.out = io.StringIO()
        self.relay = Relay(self.log, self.out)

    def append(self, text):
        with open(self.log, "a", encoding="utf-8", newline="") as log:
            log.write(text)

    def test_only_download_lines(self):
        self.append("# фоновый процесс 123, порт 5000\n"
                    "скачиваю https://example.org/vad.onnx - один раз, может занять несколько минут\n"
                    "\r  1 / 3 МБ\r  2 / 3 МБ\r  3 / 3 МБ\n"
                    "Fetching 2 files:  50%|#####     | 1/2\n"
                    "# Hugging Face недоступен: ConnectionError: нет сети\n"
                    "скачиваю org/gigaam с Hugging")  # строка ещё пишется
        self.relay.poll()
        self.assertEqual(self.out.getvalue().splitlines(), [
            "скачиваю https://example.org/vad.onnx - один раз, может занять несколько минут",
            "  3 / 3 МБ",
            "# Hugging Face недоступен: ConnectionError: нет сети"])
        self.append(" Face - один раз\n")
        self.relay.poll()
        self.assertEqual(self.out.getvalue().splitlines()[-1], "скачиваю org/gigaam с Hugging Face - один раз")

    def test_call_relays_while_waiting(self):
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)

        def serve():
            conn, _ = listener.accept()
            with conn:
                conn.recv(65536)
                self.append("скачиваю https://example.org/model.tar.bz2 - один раз\n")
                time.sleep(1.2)  # ответ - после нескольких опросов журнала
                conn.sendall(b'{"ok": true}\n')

        threading.Thread(target=serve, daemon=True).start()
        info = {"port": listener.getsockname()[1], "key": "k"}
        self.assertEqual(_call(info, {"cmd": "say"}, relay=self.relay), {"ok": True})
        self.assertEqual(self.out.getvalue(), "скачиваю https://example.org/model.tar.bz2 - один раз\n")

    def test_trimmed_log_not_replayed(self):
        """Журнал обрезал запуск процесса другой командой: старые строки не показываются, новые - да."""
        self.log.write_text("", encoding="utf-8")
        self.relay.poll()
        self.append("скачиваю новое - один раз\n")
        self.relay.poll()
        self.assertEqual(self.out.getvalue(), "скачиваю новое - один раз\n")


if __name__ == "__main__":
    unittest.main()
