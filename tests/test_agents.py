"""Подключения к агентам (#168): копии скилла обновляются из пакета, чужое и новое не трогается."""

import hashlib
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bormotograf.commands import agents, agentscan

PACKAGED_SKILL = agents.packaged_skill  # настоящая: в AgentsTest она подменена

SKILL = """---
name: {name}
description: тест
metadata:
  version: "{version}"
---

# Голос через `bormo`
{body}
"""


class AgentsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.packaged = self.home / "package" / "SKILL.md"
        self.write(self.packaged, "bormo", "0.13.0", "новый")
        for patcher in (mock.patch.dict(os.environ, {"HOME": str(self.home), "BORMO_MODELS": str(self.home / "m"),
                                                     "USERPROFILE": str(self.home)}),
                        mock.patch.object(agents, "_version", return_value="0.13.0"),
                        mock.patch.object(agents, "packaged_skill", return_value=self.packaged),
                        mock.patch.object(agentscan, "claude_plugin", return_value=None),
                        mock.patch.object(agentscan, "desktop_extension", return_value=None)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, path, name, version, body):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(SKILL.format(name=name, version=version, body=body), encoding="utf-8")

    def test_old_copies_updated_once_others_kept(self):
        old = self.home / ".agents" / "skills" / "bormo" / "SKILL.md"
        self.write(old, "bormo", "0.10.0", "старый")
        if sys.platform != "win32":  # ~/.claude/skills - ссылка на общий каталог: та же копия, не дважды
            (self.home / ".claude").mkdir()
            (self.home / ".claude" / "skills").symlink_to(self.home / ".agents" / "skills")
        newer = self.home / ".codex" / "skills" / "bormo" / "SKILL.md"
        self.write(newer, "bormo", "0.14.0", "разработка")
        foreign = self.home / ".cursor" / "skills" / "bormo" / "SKILL.md"
        self.write(foreign, "другой", "0.1.0", "чужой скилл в каталоге с тем же именем")
        project = self.home / "work" / ".claude" / "skills" / "bormo" / "SKILL.md"
        self.write(project, "bormo", "0.10.0", "скилл проекта")

        self.assertEqual([version for *_, version in agents.installed_skills()], ["0.10.0", "0.14.0"])
        lines = agents.update()
        self.assertIn("новый", old.read_text(encoding="utf-8"))
        self.assertIn("разработка", newer.read_text(encoding="utf-8"))
        self.assertIn("чужой", foreign.read_text(encoding="utf-8"))
        self.assertIn("скилл проекта", project.read_text(encoding="utf-8"))
        (line,) = [line for line in lines if "0.10.0 -> 0.13.0" in line]
        self.assertIn("правили", line)
        (backup,) = (self.home / "m" / "backups").glob("SKILL-0.10.0-*.md")
        self.assertIn("старый", backup.read_text(encoding="utf-8"))
        self.assertIn("новой сессии", lines[-1])

    def test_released_copy_replaced_without_backup(self):
        """#228: копия совпадает со скиллом выпуска - её незачем хранить."""
        old = self.home / ".agents" / "skills" / "bormo" / "SKILL.md"
        self.write(old, "bormo", "0.10.0", "выпуск")
        released = self.home / "released-skills.txt"
        released.write_text(f"# выпуски\n0.10.0 {hashlib.sha256(old.read_bytes()).hexdigest()}\n", encoding="utf-8")
        with mock.patch.object(agents, "RELEASED_SKILLS", released):
            self.assertFalse(agents.is_edited(old))
            lines = agents.update()
        self.assertIn("новый", old.read_text(encoding="utf-8"))
        skills = [line for line in lines if line.startswith("скилл ")]
        self.assertEqual(skills, [f"скилл {agentscan.short_path(old.parent)}: 0.10.0 -> 0.13.0"])  # без "правили" и копии
        self.assertFalse((self.home / "m" / "backups").exists())

    def test_released_skills_listed(self):
        """В списке отпечатков - скилл каждого выпуска с меткой в git (метки есть не в каждой копии репозитория)."""
        root = Path(__file__).resolve().parents[1]
        try:
            tags = subprocess.run(["git", "tag"], cwd=root, capture_output=True, text=True, check=True).stdout.split()
        except (OSError, subprocess.CalledProcessError):
            tags = []
        listed = dict(line.split() for line in agents.RELEASED_SKILLS.read_text(encoding="utf-8").splitlines()
                      if line.strip() and not line.startswith("#"))
        for tag in filter(re.compile(r"\d+(\.\d+)+").fullmatch, tags):  # метки выпусков, не голосов
            skill = subprocess.run(["git", "show", f"{tag}:skills/bormo/SKILL.md"], cwd=root, capture_output=True,
                                   check=False)
            if skill.returncode == 0:
                self.assertEqual(listed.get(tag), hashlib.sha256(skill.stdout).hexdigest(), tag)

    def test_install_shared_and_claude(self):
        """--install (#175): копия скилла в общий каталог и в каталог Claude Code, повтор ничего не меняет."""
        (self.home / ".claude").mkdir()
        with mock.patch.object(agents.programs, "which", return_value=None):
            lines = agents.install()
            for folder in (".agents", ".claude"):
                skill = self.home / folder / "skills" / "bormo" / "SKILL.md"
                self.assertIn("новый", skill.read_text(encoding="utf-8"))
            self.assertEqual(sum(line.startswith("скилл поставлен") for line in lines), 2)
            self.assertIn("новой сессии", lines[-1])
            again = agents.install()
        self.assertTrue(all("обновлять не нужно" in line for line in again), again)
        self.assertEqual([version for *_, version in agents.installed_skills()], ["0.13.0", "0.13.0"])

    def test_install_updates_old_keeps_foreign(self):
        old = self.home / ".agents" / "skills" / "bormo" / "SKILL.md"
        self.write(old, "bormo", "0.10.0", "старый")
        foreign = self.home / ".claude" / "skills" / "bormo" / "SKILL.md"
        self.write(foreign, "другой", "0.1.0", "чужой")
        with mock.patch.object(agents.programs, "which", return_value=None):
            lines = agents.install()
        self.assertIn("новый", old.read_text(encoding="utf-8"))
        self.assertIn("чужой", foreign.read_text(encoding="utf-8"))
        self.assertTrue(any("0.10.0 -> 0.13.0" in line for line in lines))
        self.assertTrue(any("другой скилл" in line for line in lines))

    def test_install_without_claude_or_with_plugin(self):
        with mock.patch.object(agents.programs, "which", return_value=None):
            agents.install()  # Claude Code нет - только общий каталог
        self.assertFalse((self.home / ".claude").exists())
        (self.home / ".claude").mkdir()
        with mock.patch.object(agents.programs, "which", return_value=None), \
                mock.patch.object(agentscan, "claude_plugin", return_value=("bormo@bormotograf", "0.13.0")):
            lines = agents.install()
        self.assertFalse((self.home / ".claude" / "skills" / "bormo").exists())  # скилл даёт плагин
        self.assertTrue(any("даёт плагин" in line for line in lines))

    @unittest.skipIf(sys.platform == "win32", "ссылки на каталоги")
    def test_install_claude_link_to_shared_once(self):
        (self.home / ".agents" / "skills").mkdir(parents=True)
        (self.home / ".claude").mkdir()
        (self.home / ".claude" / "skills").symlink_to(self.home / ".agents" / "skills")
        with mock.patch.object(agents.programs, "which", return_value=None):
            lines = agents.install()
        self.assertEqual(sum(line.startswith("скилл поставлен") for line in lines), 1)

    def test_newer_copies_skip_development(self):
        """Откат (#176): заменяются выпущенные копии новее цели, а не разработка."""
        released = self.home / ".agents" / "skills" / "bormo" / "SKILL.md"
        self.write(released, "bormo", "0.14.0", "выпуск")
        dev = self.home / ".codex" / "skills" / "bormo" / "SKILL.md"
        self.write(dev, "bormo", "0.15.0.dev0", "разработка")
        repo = self.home / "src" / "bormo"
        (repo / ".git").mkdir(parents=True)
        self.write(repo / "skills" / "bormo" / "SKILL.md", "bormo", "0.15.0", "из репозитория")
        if sys.platform != "win32":
            (self.home / ".cursor" / "skills").mkdir(parents=True)
            (self.home / ".cursor" / "skills" / "bormo").symlink_to(repo / "skills" / "bormo")
        (self.home / ".git").mkdir()  # домашний каталог - репозиторий настроек: не разработка bormo
        found = agents.newer_copies("0.13.0")
        self.assertEqual([(version, edited) for _, _, version, edited in found], [("0.14.0", True)])
        self.assertEqual(agents.newer_copies("0.14.0"), [])

    def test_nothing_connected(self):
        self.assertEqual(agents.update(), ["к агентам ничего не подключено, обновлять нечего"])
        self.assertIn("скилл bormo в общих каталогах скиллов: нет, поставить - bormo agents --install-skill", agents.status())

    def test_desktop_and_plugin_hints(self):
        calls = []
        with mock.patch.object(agentscan, "desktop_extension", return_value="0.7.1"), \
                mock.patch.object(agentscan, "claude_plugin", return_value=("bormo@bormotograf", "0.12.0")), \
                mock.patch.object(agents.programs, "which", return_value="/bin/claude"), \
                mock.patch.object(agents, "_run", side_effect=lambda cmd, label: calls.append(cmd) or f"{label}: ок"):
            lines = agents.update()
        self.assertEqual(calls, [["/bin/claude", "plugin", "marketplace", "update", "bormotograf"],
                                 ["/bin/claude", "plugin", "update", "bormo@bormotograf"]])
        self.assertTrue(any("bormotograf.mcpb" in line for line in lines))

    def test_packaged_skill_in_sources(self):
        found = PACKAGED_SKILL()  # в исходниках скилл - skills/bormo, вне пакета
        self.assertEqual(found, Path(__file__).resolve().parents[1] / "skills" / "bormo" / "SKILL.md")
        self.assertIsNotNone(agents.skill_version(found))


class UpdateRunTest(unittest.TestCase):
    """bormo update после установки запускает bormo agents --update новой версии; --no-agents - нет."""

    def run_update(self, **kw):
        import io

        from bormotograf.commands import update
        from bormotograf.system import uvtool

        with mock.patch.object(update, "fetch_versions", return_value=["0.12.0", "0.13.0"]), \
                mock.patch.object(update, "_remember"), mock.patch.object(uvtool, "find_uv", return_value="/bin/uv"), \
                mock.patch.object(update, "_uv_tool_install", return_value=True), \
                mock.patch.object(uvtool, "torch_installed", return_value=False), \
                mock.patch.object(uvtool, "uv_env", return_value={}), \
                mock.patch.object(uvtool, "uv_output", return_value="/home/u/.local/bin\n"), \
                mock.patch.object(update.sys, "platform", "linux"), mock.patch("bormotograf.client.server.stop"), \
                mock.patch.object(update.subprocess, "run", return_value=mock.Mock(returncode=0)) as run, \
                mock.patch("sys.stdout", io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(update.run("0.12.0", **kw), 0)
        return [call.args[0] for call in run.call_args_list]

    def test_agents_updated_by_new_version(self):
        commands = self.run_update()
        self.assertEqual(commands[-1], [str(Path("/home/u/.local/bin") / "bormo"), "agents", "--update"])

    def test_no_agents(self):
        self.assertEqual(len(self.run_update(agents=False)), 1)  # только uv tool install


if __name__ == "__main__":
    unittest.main()
