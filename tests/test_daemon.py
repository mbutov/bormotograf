"""Общий фоновый процесс глазами команд: запуск, смена версии, остановка (native/bormotograf/src/client)."""

import os
import signal
import sys
import unittest
from pathlib import Path

from bormotograf.core import models
from bormotograf.system import procs
from tests.bormo import Bormo
from tests.daemon import Daemon, available, until


def tree(pid):
    """Процесс и все его потомки."""
    table = [(child, parent) for child, parent, *_ in procs.processes()]
    found = [pid]
    for known in found:
        found += [child for child, parent in table if parent == known]
    return found


@unittest.skipUnless(available(), "нет помощника с подменёнными устройствами")
class LifeTest(unittest.TestCase):
    def setUp(self):
        self.bormo = Bormo(self)

    def test_start_status_stop(self):
        self.assertEqual(self.bormo("serve", "--status").returncode, 1)
        self.assertIn("остановить - bormo serve --stop", self.bormo("serve", "--idle", "7").stderr)
        pid = self.bormo.server["pid"]
        self.assertIn("уже запущен", self.bormo("serve").stderr)
        self.assertIn(f"фоновый процесс {pid}, ", status := self.bormo.ok("serve", "--status"))
        self.assertIn("выход после 7 мин", status)
        self.assertIn(f"фоновый процесс {pid} остановлен", self.bormo("serve", "--stop").stderr)
        self.assertFalse(models.pid_alive(pid))
        self.bormo.assert_nothing_left(1)
        done = self.bormo("serve", "--stop")
        self.assertEqual((done.returncode, done.stderr), (0, "фоновый процесс не запущен\n"))

    def test_started_once_by_many(self):
        processes = [self.bormo.start("say", "раз") for _ in range(4)]
        self.assertEqual([process.wait(60) for process in processes], [0] * 4)
        self.assertEqual(sum(" supervise " in line for line in self.bormo.helpers()), 1)

    def test_outlives_command_tree(self):
        """Агент снимает фоновую задачу вместе с потомками: фоновый процесс - не потомок команды (#225)."""
        process = self.bormo.start("say", "а" * 1000)
        until(lambda: list((self.bormo.home / "playing").glob("now.*")), 30, self.bormo.helpers)
        for pid in tree(process.pid):
            os.kill(pid, signal.SIGTERM if sys.platform == "win32" else signal.SIGKILL)
        self.assertTrue(models.pid_alive(self.bormo.server["pid"]))
        self.assertEqual(self.bormo("serve", "--status").returncode, 0)

    @unittest.skipUnless(Path("/proc/self/environ").exists(), "окружение процесса видно только в Linux")
    def test_choice_of_first_command_is_its_own(self):
        """`chat --asr ru`, запустивший фоновый процесс, не меняет модель и устройства всем (#10)."""
        self.bormo.ok("say", "раз", BORMO_ASR="ru", BORMO_MIC="гарнитура", BORMO_SPEAKER="hdmi")
        environment = Path(f"/proc/{self.bormo.server['pid']}/environ").read_bytes()
        for name in (b"BORMO_ASR=", b"BORMO_MIC=", b"BORMO_SPEAKER=", b"BORMO_ENTRY="):
            self.assertNotIn(b"\0" + name, b"\0" + environment)

    def test_falling_daemon_not_waited(self):
        """Процесс падает снова и снова: команда не ждёт весь срок запуска, а работает со своим."""
        (self.bormo.home / "server.json").mkdir()
        done = self.bormo("say", "раз", timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("# фоновый процесс не запустился", done.stderr)
        self.assertGreater(self.bormo.played(), 0)
        (self.bormo.home / "server.json").rmdir()

    @unittest.skipIf(sys.platform == "win32", "Ctrl+C одному процессу в Windows не послать")
    def test_foreground_until_interrupted(self):
        process = self.bormo.start("serve", "--foreground")
        until(self.bormo.has_server, 30)
        self.bormo.ok("say", "раз")
        process.send_signal(signal.SIGINT)
        self.assertEqual(process.wait(20), 0)
        self.bormo.assert_nothing_left(1)


@unittest.skipUnless(available(), "нет помощника с подменёнными устройствами")
class OtherVersionTest(unittest.TestCase):
    """Процесс другой версии со слушающими командами не останавливается (#80)."""

    def setUp(self):
        self.old = Daemon(self)
        self.bormo = Bormo(self, BORMO_MODELS=str(self.old.home))

    def test_busy_kept(self):
        listener = self.old.listen("mic")
        done = self.bormo("say", "раз")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("другой версии bormo (проверка) слушает для 1", done.stderr)
        self.assertGreater(self.bormo.played(), 0)
        refused = self.bormo("serve")
        self.assertEqual(refused.returncode, 1)
        self.assertIn("заменить его - bormo serve --stop", refused.stderr)
        self.assertIsNone(self.old.process.poll())
        self.assertFalse(listener.closed.is_set())
        self.old.close()  # здесь: команда stop из Bormo ждала бы процесс, который дождаться может только этот

    def test_idle_replaced(self):
        self.bormo.ok("say", "раз")
        self.assertIsNotNone(self.old.process.wait(20))
        self.assertNotEqual(self.old._info()["pid"], self.old.info["pid"])


if __name__ == "__main__":
    unittest.main()
