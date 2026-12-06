"""Проверка версии: сравнение номеров, выпуски PyPI, напоминание."""

import io
import unittest
from contextlib import redirect_stderr
from unittest import mock

from bormotograf import update


class UpdateTest(unittest.TestCase):
    def test_parse_orders_dev_before_release(self):
        self.assertLess(update.parse("0.1.0"), update.parse("0.2.0.dev0"))
        self.assertLess(update.parse("0.2.0.dev0"), update.parse("0.2.0"))
        self.assertLess(update.parse("0.9.0"), update.parse("0.10.0"))
        self.assertIsNone(update.parse("неизвестна"))

    def test_releases_skip_prereleases_yanked_and_empty(self):
        data = {"releases": {
            "0.1.0": [{"yanked": False}],
            "0.2.0": [{"yanked": True}],
            "0.3.0rc1": [{"yanked": False}],
            "0.3.0.dev0": [{"yanked": False}],
            "0.4.0": [],
            "0.5.0": [{"yanked": True}, {"yanked": False}],
        }}
        self.assertEqual(update.releases(data), {"0.1.0", "0.5.0"})

    def test_notify_only_when_newer(self):
        for latest, shown in (("0.3.0", True), ("0.2.0", False), (None, False)):
            err = io.StringIO()
            with mock.patch.object(update, "latest", return_value=latest), redirect_stderr(err), \
                    mock.patch.dict("os.environ", {}, clear=False):
                update.os.environ.pop("BORMO_NO_UPDATE_CHECK", None)
                update.notify("0.2.0")
            self.assertEqual("bormo update" in err.getvalue(), shown, latest)


if __name__ == "__main__":
    unittest.main()
