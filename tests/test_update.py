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
            with mock.patch.object(update, "cached", return_value=(update.time.time(), latest)), redirect_stderr(err), \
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
            with mock.patch.object(update, "fetch_versions") as fetch:
                self.assertIsNone(update.notify("0.2.0"))
                fetch.assert_not_called()  # 0 - и в сеть не ходит
            self.assertEqual(err.getvalue(), "")
            self.assertEqual(update.set_check_period("неделя"), 2)
            self.assertEqual(update.load_config(), {"update_check_period": "0"})
            # кэш трёхдневной давности: при сроке 1w - из кэша, при 12h - заново с PyPI
            cache = update.models.home() / "update.json"
            cache.write_text(f'{{"checked": {time.time() - 3 * 86400}, "latest": "9.0.0"}}', encoding="utf-8")
            update.set_check_period("1w")
            with mock.patch.object(update, "fetch_versions") as fetch:
                self.assertIsNone(update.notify("0.2.0"))
                fetch.assert_not_called()
            self.assertIn("bormo update --check-period 0", err.getvalue())
            update.set_check_period("12H")
            self.assertEqual(update.load_config(), {"update_check_period": "12h"})
            # кэш устарел: напоминание по нему сразу, PyPI - в фоне, новая версия - со следующего запуска
            with mock.patch.object(update, "fetch_versions", return_value={"9.1.0"}) as fetch:
                update.notify("0.2.0").join(5)
                fetch.assert_called_once()
            self.assertIn("9.0.0", err.getvalue())
            self.assertNotIn("9.1.0", err.getvalue())
            with mock.patch.object(update, "fetch_versions") as fetch:
                self.assertIsNone(update.notify("0.2.0"))
                fetch.assert_not_called()
            self.assertIn("9.1.0", err.getvalue())
            update.save_config({"update_check_period": 5})
            self.assertEqual(update.check_period(), 86400)  # испорченная - по умолчанию

    def test_notify_does_not_wait_for_network(self):
        """PyPI отвечает долго: команда не ждёт, проверка идёт в фоне."""
        import tempfile
        import threading

        release = threading.Event()

        def slow(timeout=None):
            release.wait(5)
            return {"9.1.0"}

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict("os.environ", {"XDG_CONFIG_HOME": tmp, "BORMO_MODELS": tmp}, clear=False), \
                mock.patch.object(update, "fetch_versions", slow), redirect_stderr(io.StringIO()):
            update.os.environ.pop("BORMO_NO_UPDATE_CHECK", None)
            start = update.time.monotonic()
            thread = update.notify("0.2.0")
            self.assertLess(update.time.monotonic() - start, 0.5)
            self.assertTrue(thread.is_alive())
            release.set()
            thread.join(5)
            self.assertEqual(update.cached()[1], "9.1.0")


class RunTest(unittest.TestCase):
    """bormo update: команда uv (#163)."""

    def test_install_command(self):
        with mock.patch.object(update, "fetch_versions", return_value=["0.11.1", "0.12.0"]), \
                mock.patch.object(update, "_remember"), \
                mock.patch.object(update, "_find_uv", return_value="/bin/uv"), \
                mock.patch.object(update, "_uv_tool_install", return_value=True), \
                mock.patch.object(update, "_torch_installed", return_value=False), \
                mock.patch.object(update, "_uv_env", return_value={}), \
                mock.patch.object(update, "_agents_command", return_value=None), \
                mock.patch.object(update.sys, "platform", "linux"), \
                mock.patch("bormotograf.server.stop") as stop, \
                mock.patch.object(update.subprocess, "run", return_value=mock.Mock(returncode=0)) as run, \
                mock.patch("sys.stdout", io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(update.run("0.11.1"), 0)
        stop.assert_called_once()  # фоновый процесс - до замены файлов
        command = run.call_args.args[0]
        self.assertEqual(command[:6], ["/bin/uv", "tool", "install", "--force", "--python", "3.13"])
        self.assertIn("bormotograf==0.12.0", command)
        # список версий заново - и у помощника, он закреплён точной версией (#156)
        self.assertEqual([command[i + 1] for i, a in enumerate(command) if a == "--refresh-package"],
                         ["bormotograf", "bormotograf-native"])


if __name__ == "__main__":
    unittest.main()
