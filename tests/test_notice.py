"""Сообщение о новой версии: узнаёт её отдельный процесс, говорит следующая команда."""

import json
import time
import unittest

from hubserver import HubServer

from bormotograf.core import helper
from tests.bormo import Bormo
from tests.daemon import until

NEW = "99.1.0"
COMMAND = ("say", "-n", "раз")


def published(*versions):
    releases = {version: [{"yanked": False}] for version in versions}
    return {"pypi/bormotograf/json": json.dumps({"releases": releases}).encode()}


@unittest.skipUnless(helper.path(), "нет помощника bormotograf")
class NoticeTest(unittest.TestCase):
    def setUp(self):
        self.server = HubServer(published("0.1.0", NEW))
        self.server.__enter__()
        self.addCleanup(self.server.__exit__, None, None, None)
        self.bormo = Bormo(self, BORMO_NO_UPDATE_CHECK="", BORMOTOGRAF_PYPI=self.server.url)
        self.known = self.bormo.home / "update.json"

    def told(self, *command, **env):
        """Что команда сказала о новой версии."""
        lines = self.bormo(*(command or COMMAND), **env).stderr.splitlines()
        return [line for line in lines if "доступна" in line]

    def remember(self, latest, days_ago=0.0):
        checked = time.time() - days_ago * 86400
        self.known.write_text(json.dumps({"checked": checked, "latest": latest}), encoding="utf-8")

    def period(self, text):
        (self.bormo.home / "bormotograf").mkdir(exist_ok=True)
        (self.bormo.home / "bormotograf" / "config.json").write_text(json.dumps({"update_check_period": text}),
                                                                     encoding="utf-8")

    def checked(self):
        """Дождаться проверки и её итог."""
        until(lambda: self.known.exists() and time.time() - self.latest()["checked"] < 60, 20)
        return self.latest()["latest"]

    def latest(self):
        return json.loads(self.known.read_text(encoding="utf-8"))

    def test_told_by_next_command(self):
        self.assertEqual(self.told(), [])
        self.assertEqual(self.checked(), NEW)
        (line,) = self.told()
        installed = self.bormo.ok("--version").split()[1]
        self.assertIn(f"{NEW} (установлена {installed})", line)
        self.assertEqual(len(self.server.requests), 1)  # срок не вышел

    def test_old_answer_checked_again(self):
        self.remember("98.0.0", days_ago=2)
        self.assertIn("98.0.0", self.told()[0])  # пока - известная
        self.assertEqual(self.checked(), NEW)

    def test_known_version_kept_without_network(self):
        """Сети нет - известная версия не забыта, следующая проверка - через срок (#209)."""
        self.remember("98.0.0", days_ago=2)
        self.told(BORMOTOGRAF_PYPI="http://127.0.0.1:1")
        self.assertEqual(self.checked(), "98.0.0")

    def test_when_not_told(self):
        self.remember("0.0.1")
        self.assertEqual(self.told(), [])
        self.remember(NEW)
        self.assertEqual(self.told(BORMO_NO_UPDATE_CHECK="1"), [])
        # вывод chat читает агент: в нём только фразы (#268)
        self.assertEqual(self.told("chat", "--mic", "нет-такого"), [])
        self.period("0")
        self.assertEqual(self.told(), [])
        self.assertEqual(self.server.requests, [])

    def test_period(self):
        self.remember("98.0.0", days_ago=3)
        self.period("1w")
        self.assertEqual(len(self.told()), 1)
        self.assertEqual(self.server.requests, [])
        self.period(5)  # испорченный - раз в сутки
        self.told()
        self.assertEqual(self.checked(), NEW)


if __name__ == "__main__":
    unittest.main()
