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

    def test_period_units(self):
        p = update.period_seconds
        self.assertEqual((p("12h"), p("3d"), p("2w"), p("1m"), p("0"), p("1.5D")),
                         (12 * 3600, 3 * 86400, 14 * 86400, 30 * 86400, 0, 1.5 * 86400))
        for bad in ("3", "1y", "-1d", "d", "", "0d1"):
            self.assertIsNone(p(bad), bad)

    def test_check_period_in_config(self):
        import tempfile
        import time

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict("os.environ", {"XDG_CONFIG_HOME": tmp, "BORMO_MODELS": tmp}, clear=False), \
                redirect_stderr(io.StringIO()) as err, mock.patch("sys.stdout", io.StringIO()):
            update.os.environ.pop("BORMO_NO_UPDATE_CHECK", None)
            self.assertEqual(update.check_period(), 86400)
            update.set_check_period("0")
            self.assertEqual(update.load_config(), {"update_check_period": "0"})
            with mock.patch.object(update, "latest") as latest:
                update.notify("0.2.0")
                latest.assert_not_called()  # 0 - и в сеть не ходит
            self.assertEqual(err.getvalue(), "")
            self.assertEqual(update.set_check_period("неделя"), 2)
            self.assertEqual(update.load_config(), {"update_check_period": "0"})
            # кэш трёхдневной давности: при сроке 1w - из кэша, при 12h - заново с PyPI
            cache = update.models.home() / "update.json"
            cache.write_text(f'{{"checked": {time.time() - 3 * 86400}, "latest": "9.0.0"}}', encoding="utf-8")
            update.set_check_period("1w")
            with mock.patch.object(update, "fetch_versions") as fetch:
                update.notify("0.2.0")
                fetch.assert_not_called()
            self.assertIn("bormo update --check-period 0", err.getvalue())
            update.set_check_period("12H")
            self.assertEqual(update.load_config(), {"update_check_period": "12h"})
            with mock.patch.object(update, "fetch_versions", return_value={"9.1.0"}) as fetch:
                update.notify("0.2.0")
                fetch.assert_called_once()
            self.assertIn("9.1.0", err.getvalue())
            update.save_config({"update_check_period": 5})
            self.assertEqual(update.check_period(), 86400)  # испорченная - по умолчанию

if __name__ == "__main__":
    unittest.main()
