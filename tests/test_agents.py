"""Подключения к агентам (#168): копии скилла обновляются из пакета, чужое и новое не трогается."""

import hashlib
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

from fakeprograms import Machine

import bormotograf
from bormotograf.core import helper

ROOT = Path(__file__).resolve().parents[1]
SKILL = """---
name: {name}
description: тест
metadata:
  version: "{version}"
---

# Голос через `bormo`
{body}
"""
PLUGIN = json.dumps([{"id": "bormo@bormotograf", "version": "0.12.0"}])


def skill(version, body="", name="bormo"):
    return SKILL.format(name=name, version=version, body=body)


def package(machine, version, body="новый", released=None):
    """Каталог пакета bormotograf со скиллом версии version; released - {версия: скилл выпуска}."""
    folder = machine.home.parent / f"package-{version}"
    sums = [f"{known} {hashlib.sha256(text.encode()).hexdigest()}\n" for known, text in (released or {}).items()]
    for path, text in (("skill/SKILL.md", skill(version, body)),
                       ("commands/released-skills.txt", "# выпуски\n" + "".join(sums))):
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / path).write_text(text, encoding="utf-8", newline="\n")
    return folder


def shared(path):
    return f"{path}/skills/bormo/SKILL.md"


@unittest.skipUnless(helper.path(), "нет помощника bormotograf")
class AgentsTest(unittest.TestCase):
    def setUp(self):
        self.machine = Machine(self)
        self.home = self.machine.home
        self.use("0.13.0")

    def use(self, version, **options):
        self.machine.known |= {"version": version, "package": package(self.machine, version, **options)}

    def agents(self, *argv):
        return self.machine.lines("agents", *argv)

    def text(self, path):
        return (self.home / path).read_text(encoding="utf-8")

    def test_old_copies_updated_once_others_kept(self):
        self.machine.write(shared(".agents"), skill("0.10.0", "старый"))
        if sys.platform != "win32":  # ~/.claude/skills - ссылка на общий каталог: та же копия, не дважды
            (self.home / ".claude").mkdir()
            (self.home / ".claude" / "skills").symlink_to(self.home / ".agents" / "skills")
        self.machine.write(shared(".codex"), skill("0.14.0", "разработка"))
        self.machine.write(shared(".cursor"), skill("0.1.0", "чужой скилл в каталоге с тем же именем", "другой"))
        self.machine.write(shared("work/.claude"), skill("0.10.0", "скилл проекта"))

        shown = [line for line in self.agents() if line.startswith("скилл: ")]
        self.assertEqual([re.search(r"версия ([\d.]+)", line)[1] for line in shown], ["0.10.0", "0.14.0"])
        self.assertTrue(shown[0].endswith("(старше этой версии)"), shown)
        lines = self.agents("--update")
        self.assertIn("новый", self.text(shared(".agents")))
        self.assertIn("разработка", self.text(shared(".codex")))
        self.assertIn("чужой", self.text(shared(".cursor")))
        self.assertIn("скилл проекта", self.text(shared("work/.claude")))
        (line,) = [line for line in lines if "0.10.0 -> 0.13.0" in line]
        self.assertIn("правили", line)
        (backup,) = self.machine.backups("SKILL-0.10.0-*.md")
        self.assertIn("старый", backup.read_text(encoding="utf-8"))
        self.assertIn("новой сессии", lines[-1])

    def test_every_edited_copy_saved(self):
        """Две правленые копии одной версии: сохранены обе, а не последняя (#273)."""
        self.machine.write(shared(".agents"), skill("0.10.0", "первая"))
        self.machine.write(shared(".codex"), skill("0.10.0", "вторая"))
        self.agents("--update")
        saved = [path.read_text(encoding="utf-8") for path in self.machine.backups("SKILL-0.10.0-*.md")]
        self.assertEqual({text.splitlines()[-1] for text in saved}, {"первая", "вторая"})

    def test_released_copy_replaced_without_backup(self):
        """#228: копия совпадает со скиллом выпуска - её незачем хранить."""
        old = self.machine.write(shared(".agents"), skill("0.10.0", "выпуск"))
        self.use("0.13.0", released={"0.10.0": old.read_bytes().decode("utf-8")})
        lines = self.agents("--update")
        self.assertIn("новый", old.read_text(encoding="utf-8"))
        place = Path("~", ".agents", "skills", "bormo")
        self.assertEqual(lines[0], f"скилл {place}: 0.10.0 -> 0.13.0")  # без "правили" и копии
        self.assertEqual(self.machine.backups("*"), [])

    def test_install_shared_and_claude(self):
        """--install-skill (#175): копия скилла в общий каталог и в каталог Claude Code, повтор ничего не меняет."""
        (self.home / ".claude").mkdir()
        lines = self.agents("--install-skill")
        for folder in (".agents", ".claude"):
            self.assertIn("новый", self.text(shared(folder)))
        self.assertEqual(sum(line.startswith("скилл поставлен") for line in lines), 2)
        self.assertIn("новой сессии", lines[-1])
        again = self.agents("--install-skill")
        self.assertTrue(all("обновлять не нужно" in line for line in again), again)

    def test_install_updates_old_keeps_foreign(self):
        self.machine.write(shared(".agents"), skill("0.10.0", "старый"))
        self.machine.write(shared(".claude"), skill("0.1.0", "чужой", "другой"))
        lines = self.agents("--install-skill")
        self.assertIn("новый", self.text(shared(".agents")))
        self.assertIn("чужой", self.text(shared(".claude")))
        self.assertTrue(any("0.10.0 -> 0.13.0" in line for line in lines))
        self.assertTrue(any("другой скилл" in line for line in lines))

    def test_install_without_claude_or_with_plugin(self):
        self.agents("--install-skill")  # Claude Code нет - только общий каталог
        self.assertFalse((self.home / ".claude").exists())
        self.machine.add("claude", {"plugin list --json": PLUGIN})
        lines = self.agents("--install-skill")
        self.assertFalse((self.home / ".claude").exists())  # скилл даёт плагин
        self.assertTrue(any("даёт плагин bormo@bormotograf" in line for line in lines), lines)

    @unittest.skipIf(sys.platform == "win32", "ссылки на каталоги")
    def test_install_claude_link_to_shared_once(self):
        (self.home / ".agents" / "skills").mkdir(parents=True)
        (self.home / ".claude").mkdir()
        (self.home / ".claude" / "skills").symlink_to(self.home / ".agents" / "skills")
        lines = self.agents("--install-skill")
        self.assertEqual(sum(line.startswith("скилл поставлен") for line in lines), 1)

    def test_nothing_connected(self):
        self.assertEqual(self.agents("--update"), ["к агентам ничего не подключено, обновлять нечего"])
        self.assertIn("скилл bormo в общих каталогах скиллов: нет, поставить - bormo agents --install-skill",
                      self.agents())

    def test_plugin_and_extensions(self):
        """Плагин и расширение Gemini CLI обновляются своими командами, Claude Desktop - сам пользователь."""
        self.machine.add("claude", {"plugin list --json": PLUGIN})
        self.machine.add("gemini", code=1, said="# сбой\nнет сети")
        self.machine.write(".gemini/extensions/bormo/gemini-extension.json", '{"version": "0.11.0"}')
        desktop = self.machine.application("Claude") / "Claude Extensions" / "x" / "manifest.json"
        self.machine.write(desktop, '{"name": "bormotograf", "version": "0.7.1"}')
        shown = self.agents()
        for line in ("плагин Claude Code: bormo@bormotograf, версия 0.12.0",
                     "расширение Gemini CLI: версия 0.11.0", "расширение Claude Desktop: версия 0.7.1"):
            self.assertIn(line, shown)
        lines = self.agents("--update")
        self.assertEqual([call for call in self.machine.calls("claude") if "update" in call],
                         [["plugin", "marketplace", "update", "bormotograf"],
                          ["plugin", "update", "bormo@bormotograf"]])
        self.assertEqual(lines[0], "плагин Claude Code: обновлён")
        self.assertIn("не обновился (нет сети), обновить вручную: ", lines[1])
        self.assertTrue(lines[1].endswith("extensions update bormo"), lines[1])
        self.assertIn("bormotograf.mcpb", lines[2])
        self.assertIn("новой сессии", lines[3])


class ReleasedSkillsTest(unittest.TestCase):
    LISTED = Path(bormotograf.__file__).parent / "commands" / "released-skills.txt"

    def test_every_release_listed(self):
        """В списке отпечатков - скилл каждого выпуска с меткой в git (метки есть не в каждой копии репозитория)."""
        try:
            tags = subprocess.run(["git", "tag"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
        except (OSError, subprocess.CalledProcessError):
            tags = []
        listed = dict(line.split() for line in self.LISTED.read_text(encoding="utf-8").splitlines()
                      if line.strip() and not line.startswith("#"))
        for tag in filter(re.compile(r"\d+(\.\d+)+").fullmatch, tags):  # метки выпусков, не голосов
            released = subprocess.run(["git", "show", f"{tag}:skills/bormo/SKILL.md"], cwd=ROOT, capture_output=True,
                                      check=False)
            if released.returncode == 0:
                self.assertEqual(listed.get(tag), hashlib.sha256(released.stdout).hexdigest(), tag)

    @unittest.skipUnless(helper.path() and (ROOT / "skills").is_dir(), "нет помощника или исходников")
    def test_skill_of_sources_found(self):
        """В исходниках скилл - skills/bormo, вне пакета."""
        machine = Machine(self)
        machine.known |= {"version": "0.13.0", "package": ROOT / "src" / "bormotograf"}
        machine.lines("agents", "--install-skill")
        self.assertEqual((machine.home / shared(".agents")).read_text(encoding="utf-8"),
                         (ROOT / "skills" / "bormo" / "SKILL.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
