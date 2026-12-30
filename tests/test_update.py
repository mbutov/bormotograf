"""bormo update: какая версия ставится, команда uv, что после неё (#163). Напоминание о новой - test_notice.py."""

import json
import re
import sys
import unittest
from pathlib import Path

from fakeprograms import Machine
from hubserver import HubServer
from test_agents import package, shared, skill

from bormotograf.core import helper

RELEASES = {"0.11.0": True, "0.12.0": False, "0.13.0": False, "0.14.0": False, "0.15.0.dev1": False}  # отозван ли
TORCH = ["--index", "https://download.pytorch.org/whl/cpu", "--index-strategy", "unsafe-best-match"]
INSTALL = ["tool", "install"]


@unittest.skipUnless(helper.path(), "нет помощника bormotograf")
class UpdateTest(unittest.TestCase):
    """uv подменён: "ставит" в окружение, где пакет новой версии уже лежит."""

    def setUp(self):
        self.machine = Machine(self)
        releases = {version: [{"yanked": yanked}] for version, yanked in RELEASES.items()}
        server = HubServer({"pypi/bormotograf/json": json.dumps({"releases": releases}).encode()})
        server.__enter__()
        self.addCleanup(server.__exit__)
        self.machine.env["BORMOTOGRAF_PYPI"] = server.url
        self.tools = self.machine.home.parent / "tools"
        self.programs = self.machine.home.parent / "programs"
        self.environment = self.tools / "bormotograf"
        python = self.environment / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        python.parent.mkdir(parents=True)
        python.touch()
        self.packages = self.machine.home.parent / "packages"
        self.packages.mkdir()
        self.machine.known |= {"python": python, "packages": self.packages}
        self.uv()

    def uv(self, help="--system-certs", **options):
        self.machine.add("uv", {"tool dir": str(self.tools), "tool dir --bin": str(self.programs), "help": help},
                         **options)

    def update(self, version, *argv, **env):
        """bormo update, запущенный из версии version."""
        self.machine.known.update(version=version, package=package(self.machine, version))
        return self.machine("update", *argv, **env)

    def installs(self):
        """Команды uv, которые ставят bormo."""
        return [call for call in self.machine.calls("uv") if call[:2] == INSTALL]

    def test_latest_installed(self):
        done = self.update("0.12.0")
        self.assertEqual(done.returncode, 0, done.stderr)
        # список версий заново - и у помощника, он закреплён точной версией (#156)
        self.assertEqual(self.installs(), [[
            *INSTALL, "--force", "--python", "3.13", "--refresh-package", "bormotograf", "--refresh-package",
            "bormotograf-native", "bormotograf==0.14.0"]])
        self.assertIn("ставлю bormotograf 0.14.0", done.stderr)
        self.assertIn("готово: bormotograf 0.14.0", done.stdout)
        known = json.loads((self.machine.models / "update.json").read_text(encoding="utf-8"))
        self.assertEqual(known["latest"], "0.14.0")

    def test_silero_kept(self):
        """С Silero torch - с индекса PyTorch для процессора, без --torch-backend: на него uv
        предупреждает "experimental" (#213)."""
        (self.packages / "torch").mkdir()
        self.assertEqual(self.update("0.12.0").returncode, 0)
        ((*_, wanted, _, _, _, _),) = self.installs()
        self.assertEqual(wanted, "bormotograf[silero]==0.14.0")
        self.assertEqual(self.installs()[0][-4:], TORCH)

    def test_nothing_to_install(self):
        for current, argv, said in (("0.14.0", (), "уже установлена bormotograf 0.14.0, она последняя"),
                                    ("0.13.0", ("0.13.0",), "уже установлена bormotograf 0.13.0"),
                                    ("0.15.0.dev0", (), "она новее выпущенной 0.14.0")):
            done = self.update(current, *argv)
            self.assertEqual((done.returncode, self.installs()), (0, []), done.stderr)
            self.assertIn(said, done.stdout)

    def test_unknown_version(self):
        for version in ("0.11.0", "0.15.0.dev1", "9.9.9"):  # отозвана, не выпущена, нет такой
            done = self.update("0.12.0", version)
            self.assertEqual((done.returncode, self.installs()), (1, []))
            self.assertIn(f"версии {version} нет, выпущены: 0.12.0, 0.13.0, 0.14.0", done.stderr)

    def test_no_network(self):
        done = self.update("0.12.0", BORMOTOGRAF_PYPI="http://127.0.0.1:1")
        self.assertEqual(done.returncode, 1)
        self.assertIn("не удалось узнать выпуски bormotograf: ", done.stderr)
        self.assertEqual(done.stderr.count("http://127.0.0.1:1/pypi/bormotograf/json"), 1)

    def test_not_uv_tool(self):
        self.machine.known["python"] = self.machine.home / "venv" / "bin" / "python"
        done = self.update("0.12.0")
        self.assertEqual((done.returncode, self.installs()), (1, []))
        self.assertIn("поставлен не через uv tool install", done.stderr)

    def test_failed_install(self):
        self.uv(code=2, failing="tool install")
        done = self.update("0.12.0")
        self.assertEqual(done.returncode, 0 if sys.platform == "win32" else 2)  # там ставит уже другой процесс
        self.assertRegex(done.stderr, "uv завершился с кодом 2, команда: .*uv.* tool install --force")
        self.assertNotIn("готово", done.stdout)

    def test_system_certificates(self):
        """PyPI за прокси компании открывается с сертификатами системы; старый uv знает их под другим именем."""
        self.assertEqual(self.update("0.12.0").returncode, 0)
        self.uv(help="--native-tls")
        self.assertEqual(self.update("0.12.0").returncode, 0)
        used = [[name for name in ("UV_SYSTEM_CERTS", "UV_NATIVE_TLS") if name in env]
                for env, args in self.machine.started("uv") if args[:2] == INSTALL]
        self.assertEqual(used, [["UV_SYSTEM_CERTS"], ["UV_NATIVE_TLS"]])

    @unittest.skipIf(sys.platform == "win32", "программа bormo там - .exe: проверяется на настоящей установке")
    def test_agents_updated_by_new_version(self):
        self.machine.add("bormo", folder=self.programs)
        self.assertEqual(self.update("0.12.0").returncode, 0)
        self.assertEqual(self.machine.calls("bormo", self.programs), [["agents", "--update"]])
        self.assertEqual(self.update("0.12.0", "--no-agents").returncode, 0)
        self.assertEqual(len(self.machine.calls("bormo", self.programs)), 1)
        self.machine.add("bormo", folder=self.programs, code=3)
        self.assertIn("подключения к агентам не обновлены (код 3): bormo agents --update", self.update("0.12.0").stderr)

    def installed(self, version, has_skill=True):
        """Пакет, который "поставит" uv."""
        library = "Lib" if sys.platform == "win32" else "lib/python3.13"
        folder = self.environment / library / "site-packages" / "bormotograf"
        folder.mkdir(parents=True)
        if has_skill:
            (folder / "skill").mkdir()
            (folder / "skill" / "SKILL.md").write_text(skill(version, "прежний"), encoding="utf-8")

    def test_downgrade_replaces_newer_skill(self):
        """Откат (#176): копии скилла новее цели - скиллом поставленной версии, разработка не тронута."""
        self.installed("0.12.0")
        released = self.machine.write(shared(".agents"), skill("0.14.0", "выпуск"))
        dev = self.machine.write(shared(".codex"), skill("0.15.0.dev0", "разработка"))
        source = self.machine.write("src/bormo/skills/bormo/SKILL.md", skill("0.15.0", "из репозитория"))
        (self.machine.home / "src" / "bormo" / ".git").mkdir()
        if sys.platform != "win32":
            (self.machine.home / ".cursor" / "skills").mkdir(parents=True)
            (self.machine.home / ".cursor" / "skills" / "bormo").symlink_to(source.parent)
        (self.machine.home / ".git").mkdir()  # домашний каталог - репозиторий настроек: не разработка bormo
        done = self.update("0.14.0", "0.12.0")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("прежний", released.read_text(encoding="utf-8"))
        self.assertIn("разработка", dev.read_text(encoding="utf-8"))
        self.assertIn("из репозитория", source.read_text(encoding="utf-8"))
        (line,) = [line for line in done.stdout.splitlines() if line.startswith("скилл ")]
        self.assertIn("0.14.0 -> 0.12.0; прежний не совпадает", line)
        (backup,) = self.machine.backups("SKILL-0.14.0-*.md")
        self.assertIn("выпуск", backup.read_text(encoding="utf-8"))

    def test_update_leaves_newer_skill(self):
        self.installed("0.13.0")
        newer = self.machine.write(shared(".agents"), skill("0.14.0", "выпуск"))
        for current, argv in (("0.12.0", ("0.13.0",)), ("0.14.0", ("0.13.0", "--no-agents"))):
            self.assertEqual(self.update(current, *argv).returncode, 0)
            self.assertIn("выпуск", newer.read_text(encoding="utf-8"))

    def test_downgrade_to_version_without_skill(self):
        self.installed("0.12.0", has_skill=False)
        copy = self.machine.write(shared(".agents"), skill("0.14.0", "выпуск"))
        self.assertIn("в его пакете скилла нет", self.update("0.14.0", "0.12.0").stdout)
        self.assertIn("выпуск", copy.read_text(encoding="utf-8"))

    def test_check_period_remembered(self):
        config = self.machine.home / ".config" / "bormotograf" / "config.json"
        self.assertIn("проверка новой версии раз в 12h", self.update("0.12.0", "--check-period", "12H").stdout)
        self.assertEqual(json.loads(config.read_text(encoding="utf-8")), {"update_check_period": "12h"})
        done = self.update("0.12.0", "--check-period", "неделя")
        self.assertEqual(done.returncode, 2)
        self.assertIn("неделя", done.stderr)
        self.assertEqual(json.loads(config.read_text(encoding="utf-8")), {"update_check_period": "12h"})
        self.assertIn("--check-period - без версии", self.update("0.12.0", "0.13.0", "--check-period", "1w").stderr)


class InstallersTest(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def test_pin_same_uv(self):
        """Оба установщика ставят одну и ту же закреплённую версию uv и сверяют сумму её установщика."""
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
