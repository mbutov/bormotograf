"""Клиент фонового процесса для команд, которые ещё на Python: звук для записи, состояние, остановка.

Запуск, смена версии и остановка - test_daemon.py, сам процесс - test_serve.py и test_hub.py.
"""
import os
import unittest
from pathlib import Path
from unittest import mock

from bormotograf.client import server
from tests.bormo import Bormo
from tests.daemon import available, until
from tests.signals import bursts


@unittest.skipUnless(available(), "нет помощника с подменёнными устройствами")
class RequestTest(unittest.TestCase):
    def setUp(self):
        self.bormo = Bormo(self, bursts([1.0], 5.0))
        patcher = mock.patch.dict(os.environ, self.bormo.env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_status_and_stop(self):
        self.assertEqual(server.status(), "фоновый процесс не запущен")
        self.bormo.ok("say", "раз")
        self.assertIn(f"фоновый процесс {self.bormo.server['pid']}, ", server.status())
        self.assertTrue(server.stop())
        self.assertTrue(server.stop())
        self.bormo.assert_nothing_left(1)

    def test_sound_held_for_recording(self):
        paths, connection = server.hold(sources=["mic", "out"])
        with connection:
            self.assertEqual({kind: Path(path).is_dir() for kind, path in paths.items()}, {"mic": True, "out": True})
        until(lambda: not self.bormo.helpers("capture"), 15, self.bormo.helpers)

    def test_no_daemon_wanted(self):
        with mock.patch.dict(os.environ, {"BORMO_NO_SERVER": "1"}):
            self.assertIsNone(server.hold(sources=["mic"]))
        self.assertFalse(self.bormo.has_server())


if __name__ == "__main__":
    unittest.main()
