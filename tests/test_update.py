"""Проверка версии: сравнение номеров, выпуски PyPI, напоминание."""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from bormotograf import parse_version
from bormotograf.commands import agents, update
from bormotograf.core import config
from bormotograf.system import uvtool


class UpdateTest(unittest.TestCase):
    def test_parse_orders_dev_before_release(self):
        self.assertLess(parse_version("0.1.0"), parse_version("0.2.0.dev0"))
        self.assertLess(parse_version("0.2.0.dev0"), parse_version("0.2.0"))
        self.assertLess(parse_version("0.9.0"), parse_version("0.10.0"))
        self.assertIsNone(parse_version("неизвестна"))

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

    def test_notify_silent_in_followed_output(self):
        """chat и live, которые читает агент, о новой версии не пишут, остальные команды и терминал - да (#268)."""
        for command, terminal, shown in (("chat", False, False), ("live", False, False), ("chat", True, True),
                                         ("live", True, True), ("say", False, True), ("devices", False, True)):
            err = io.StringIO()
            err.isatty = lambda terminal=terminal: terminal
            with mock.patch.object(update, "cached", return_value=(update.time.time(), "0.3.0")), \
                    mock.patch.object(update, "check_period", return_value=86400), redirect_stderr(err):
                update.notify("0.2.0", command)
            self.assertEqual("bormo update" in err.getvalue(), shown, (command, terminal))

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
            self.assertEqual(config.load_config(), {"update_check_period": "0"})
            with mock.patch.object(update, "fetch_versions") as fetch:
                self.assertIsNone(update.notify("0.2.0"))
                fetch.assert_not_called()  # 0 - и в сеть не ходит
            self.assertEqual(err.getvalue(), "")
            self.assertEqual(update.set_check_period("неделя"), 2)
            self.assertEqual(config.load_config(), {"update_check_period": "0"})
            # кэш трёхдневной давности: при сроке 1w - из кэша, при 12h - заново с PyPI
            cache = update.models.home() / "update.json"
            cache.write_text(f'{{"checked": {time.time() - 3 * 86400}, "latest": "9.0.0"}}', encoding="utf-8")
            update.set_check_period("1w")
            with mock.patch.object(update, "fetch_versions") as fetch:
                self.assertIsNone(update.notify("0.2.0"))
                fetch.assert_not_called()
            self.assertIn("bormo update --check-period 0", err.getvalue())
            update.set_check_period("12H")
            self.assertEqual(config.load_config(), {"update_check_period": "12h"})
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
            config.save_config({"update_check_period": 5})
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

    def test_refresh_offline_keeps_known_version(self):
        """Без сети известная новая версия остаётся в кэше, время проверки - новое (#209)."""
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict("os.environ", {"BORMO_MODELS": tmp}, clear=False):
            update._remember("9.1.0")
            before = update.cached()[0]
            with mock.patch.object(update, "fetch_versions", side_effect=OSError("нет сети")):
                self.assertEqual(update.refresh(), "9.1.0")
            checked, latest = update.cached()
            self.assertEqual(latest, "9.1.0")
            self.assertGreaterEqual(checked, before)


class RunTest(unittest.TestCase):
    """bormo update: команда uv (#163)."""

    def test_install_command(self):
        with mock.patch.object(update, "fetch_versions", return_value=["0.11.1", "0.12.0"]), \
                mock.patch.object(update, "_remember"), \
                mock.patch.object(uvtool, "find_uv", return_value="/bin/uv"), \
                mock.patch.object(update, "_uv_tool_install", return_value=True), \
                mock.patch.object(uvtool, "torch_installed", return_value=False), \
                mock.patch.object(uvtool, "uv_env", return_value={}), \
                mock.patch.object(update, "_agents_command", return_value=None), \
                mock.patch.object(update.sys, "platform", "linux"), \
                mock.patch("bormotograf.client.server.stop") as stop, \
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

    def test_silero_torch_from_cpu_index(self):
        """С Silero torch - с индекса PyTorch для процессора, без --torch-backend: на него uv
        предупреждает "experimental" (#213)."""
        with mock.patch.object(update, "fetch_versions", return_value=["0.11.1", "0.12.0"]), \
                mock.patch.object(update, "_remember"), \
                mock.patch.object(uvtool, "find_uv", return_value="/bin/uv"), \
                mock.patch.object(update, "_uv_tool_install", return_value=True), \
                mock.patch.object(uvtool, "torch_installed", return_value=True), \
                mock.patch.object(uvtool, "uv_env", return_value={}), \
                mock.patch.object(update, "_agents_command", return_value=None), \
                mock.patch.object(update.sys, "platform", "linux"), \
                mock.patch("bormotograf.client.server.stop"), \
                mock.patch.object(update.subprocess, "run", return_value=mock.Mock(returncode=0)) as run, \
                mock.patch("sys.stdout", io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(update.run("0.11.1"), 0)
        self.assertEqual(run.call_count, 1)  # без "uv ... --help"
        command = run.call_args.args[0]
        self.assertIn("bormotograf[silero]==0.12.0", command)
        self.assertNotIn("--torch-backend", command)
        self.assertEqual(command[-4:], ["--index", uvtool.PYTORCH_CPU, "--index-strategy", "unsafe-best-match"])


    def test_downgrade_replaces_newer_skill_after_install(self):
        """Откат (#176): после установки - agents --update новой версии и замена копий скилла новее неё."""
        with mock.patch.object(update, "fetch_versions", return_value=["0.13.0", "0.14.0"]), \
                mock.patch.object(update, "_remember"), \
                mock.patch.object(uvtool, "find_uv", return_value="/bin/uv"), \
                mock.patch.object(update, "_uv_tool_install", return_value=True), \
                mock.patch.object(uvtool, "torch_installed", return_value=False), \
                mock.patch.object(uvtool, "uv_env", return_value={}), \
                mock.patch.object(update, "_agents_command", return_value=["bormo", "agents", "--update"]), \
                mock.patch.object(update, "_downgrade_command", return_value=["python", "откат"]) as downgrade, \
                mock.patch.object(update, "_update_agents") as after, \
                mock.patch.object(update.sys, "platform", "linux"), \
                mock.patch("bormotograf.client.server.stop"), \
                mock.patch.object(update.subprocess, "run", return_value=mock.Mock(returncode=0)), \
                mock.patch("sys.stdout", io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(update.run("0.14.0", "0.13.0"), 0)
            downgrade.assert_called_once_with("/bin/uv", "0.13.0")
            self.assertEqual([c.args[0] for c in after.call_args_list],
                             [["bormo", "agents", "--update"], ["python", "откат"]])
            after.reset_mock()
            downgrade.reset_mock()
            self.assertEqual(update.run("0.13.0"), 0)  # обновление, не откат: копии не заменяются
            downgrade.assert_not_called()


class DowngradeScriptTest(unittest.TestCase):
    """Скрипт отката скилла: только стандартная библиотека, скилл - из поставленного пакета (#176)."""

    def run_script(self, tmp, with_skill, edited=True):
        package = Path(tmp) / "site" / "fakepkg"
        package.mkdir(parents=True)
        # кодировка - явно: в Windows по умолчанию cp1252, русский текст в нём не записать
        (package / "__init__.py").write_text("raise RuntimeError('пакет не импортируется')\n", encoding="utf-8")
        if with_skill:
            (package / "skill").mkdir()
            (package / "skill" / "SKILL.md").write_text("скилл 0.13.0", encoding="utf-8")
        copy = Path(tmp) / "skills" / "bormo" / "SKILL.md"
        copy.parent.mkdir(parents=True)
        copy.write_text("скилл 0.14.0", encoding="utf-8")
        job = {"package": "fakepkg", "target": "0.13.0", "copies": [["~/skills/bormo", str(copy), "0.14.0", edited]],
               "backups": str(Path(tmp) / "backups"), "backups_shown": "~/backups", "edited": agents.EDITED}
        out = subprocess.run([sys.executable, "-c", update.DOWNGRADE, json.dumps(job)], capture_output=True,
                             text=True, encoding="utf-8", env={**os.environ, "PYTHONPATH": str(Path(tmp) / "site")},
                             check=True).stdout
        return copy, out

    def test_replaces_and_backs_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy, out = self.run_script(tmp, with_skill=True)
            self.assertEqual(copy.read_text(encoding="utf-8"), "скилл 0.13.0")
            (backup,) = (Path(tmp) / "backups").glob("SKILL-0.14.0-*.md")
            self.assertEqual(backup.read_text(encoding="utf-8"), "скилл 0.14.0")
            self.assertIn("0.14.0 -> 0.13.0", out)
            self.assertIn("правили", out)

    def test_released_copy_without_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy, out = self.run_script(tmp, with_skill=True, edited=False)
            self.assertEqual(copy.read_text(encoding="utf-8"), "скилл 0.13.0")
            self.assertFalse((Path(tmp) / "backups").exists())
            self.assertEqual(out.strip(), "скилл ~/skills/bormo: 0.14.0 -> 0.13.0")

    def test_no_skill_in_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy, out = self.run_script(tmp, with_skill=False)
            self.assertEqual(copy.read_text(encoding="utf-8"), "скилл 0.14.0")
            self.assertIn("скилла нет", out)


class InstallersTest(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def test_pin_same_uv(self):
        """Оба установщика ставят одну и ту же закреплённую версию uv и сверяют сумму её установщика."""
        import re

        sh = (self.ROOT / "install.sh").read_text(encoding="utf-8")
        ps = (self.ROOT / "install.ps1").read_text(encoding="utf-8")
        sh_version = re.search(r"^UV_VERSION=(\S+)$", sh, re.M)
        ps_version = re.search(r'\$uvVersion = "([^"]+)"', ps)
        self.assertIsNotNone(sh_version)
        self.assertIsNotNone(ps_version)
        self.assertEqual(sh_version.group(1), ps_version.group(1))
        self.assertRegex(sh, r"(?m)^UV_INSTALLER_SHA256=[0-9a-f]{64}$")
        self.assertRegex(ps, r'\$uvInstallerSha256 = "[0-9a-f]{64}"')
        self.assertNotIn("astral.sh/uv/install", sh + ps)  # без версии в адресе - последняя uv


if __name__ == "__main__":
    unittest.main()
