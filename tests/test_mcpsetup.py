"""MCP-сервер bormo в настройках агентов: bormo agents --install-mcp (#179)."""

import json
import os
import sys
import unittest

from fakeprograms import Machine
from test_agents import PLUGIN, shared, skill

from bormotograf.core import helper

OPENCODE = ".config/opencode/opencode.jsonc"


@unittest.skipUnless(helper.path(), "нет помощника bormotograf")
class InstallMcpTest(unittest.TestCase):
    def setUp(self):
        self.machine = Machine(self)
        self.home = self.machine.home
        self.bormo = str(self.machine.add("bormo"))
        self.machine.known = {"program": self.bormo}

    def install(self, *names):
        return self.machine.lines("agents", "--install-mcp", *names)

    def status(self):
        return [line for line in self.machine.lines("agents") if line.startswith("MCP в ")]

    def servers(self, path):
        return json.loads((self.home / path).read_text(encoding="utf-8"))["mcpServers"]

    def test_all_found_skips_agents_with_skill(self):
        self.machine.add("claude")
        self.machine.write(shared(".claude"), skill("0.14.0"))
        (self.home / ".cursor").mkdir()
        config = self.machine.application("Claude") / "claude_desktop_config.json"
        self.machine.write(config, json.dumps({"mcpServers": {"other": {"command": "x"}}, "theme": 1}))
        lines = self.install()
        self.assertEqual([call for call in self.machine.calls("claude") if call[0] == "mcp"], [])  # у него уже скилл
        self.assertTrue(any("Claude Code: уже есть скилл" in line for line in lines), lines)
        self.assertEqual(self.servers(".cursor/mcp.json")["bormo"], {"command": self.bormo, "args": ["mcp"]})
        self.assertEqual(list(self.servers(config)), ["other", "bormo"])  # чужое на месте
        self.assertEqual(json.loads(config.read_text(encoding="utf-8"))["theme"], 1)
        self.assertEqual(len(self.machine.backups("claude_desktop_config-*.json")), 1)
        self.assertIn("новой сессии", lines[-1])
        self.assertEqual(sum("уже зарегистрирован" in line for line in self.install()), 2)

    def test_named_agent_with_skill_gets_mcp_by_its_command(self):
        for name in ("claude", "codex", "code"):
            self.machine.add(name)
        self.machine.write(shared(".claude"), skill("0.14.0"))
        lines = self.install("claude-code", "codex", "vscode", "gemini")
        self.assertEqual(self.machine.calls("claude")[-1],
                         ["mcp", "add", "--scope", "user", "bormo", "--", self.bormo, "mcp"])
        self.assertEqual(self.machine.calls("codex"), [["mcp", "add", "bormo", "--", self.bormo, "mcp"]])
        ((option, described),) = self.machine.calls("code")
        self.assertEqual(option, "--add-mcp")
        self.assertEqual(json.loads(described), {"name": "bormo", "command": self.bormo, "args": ["mcp"]})
        self.assertIn("MCP в Gemini CLI: Gemini CLI здесь не найден", lines)

    def test_unreadable_json_left_alone(self):
        config = self.machine.write(".cursor/mcp.json", "{ // комментарий\n}")
        lines = self.install("cursor")
        self.assertEqual(config.read_text(encoding="utf-8"), "{ // комментарий\n}")
        self.assertTrue(any("не читается как JSON" in line and '"bormo"' in line for line in lines), lines)

    @unittest.skipIf(sys.platform == "win32", "ссылки и права Unix")
    def test_keeps_mode_and_symlink(self):
        """Настройки - ссылка в dotfiles с правами 600: ссылка и права остаются, временных файлов нет (#208)."""
        real = self.machine.write("dotfiles/cursor.json", '{"mcpServers": {"other": {"env": {"TOKEN": "x"}}}}')
        real.chmod(0o600)
        link = self.home / ".cursor" / "mcp.json"
        link.parent.mkdir()
        link.symlink_to(real)
        self.assertIn("зарегистрирован", self.install("cursor")[0])
        self.assertTrue(link.is_symlink())
        self.assertEqual(set(self.servers(real)), {"other", "bormo"})
        self.assertEqual(real.stat().st_mode & 0o777, 0o600)
        self.assertEqual([p.name for folder in (real.parent, link.parent) for p in folder.iterdir()],
                         [real.name, link.name])

    def test_bom_and_empty_file(self):
        """Файл с BOM (Блокнот) и пустой файл - это JSON, bormo регистрируется (#208)."""
        for text in ("\ufeff" + '{"mcpServers": {}}', ""):
            self.machine.write(".cursor/mcp.json", text)
            self.assertIn("зарегистрирован", self.install("cursor")[0])
            self.assertIn("bormo", self.servers(".cursor/mcp.json"))

    def test_opencode_registered_only_in_mcp_section(self):
        """opencode: "bormo" в другом разделе - не регистрация; jsonc с комментариями читается (#208)."""
        self.machine.write(OPENCODE, '{\n  // "bormo": здесь не считается\n  "agent": {"bormo": {}},\n'
                                     '  "url": "https://example.com/x",\n}\n')
        self.assertEqual(self.status(), ["MCP в OpenCode: нет"])
        self.machine.write(OPENCODE, '{\n  /* мои серверы */\n  "mcp": {\n    "bormo": {"type": "local"},\n  },\n}\n')
        self.assertEqual(self.status(), ["MCP в OpenCode: есть"])

    def test_registered_and_plugin_untouched(self):
        self.machine.add("claude")
        self.machine.write(".claude.json", '{"mcpServers": {"bormo": {}}}')
        self.assertEqual(self.install("claude-code"), ["MCP в Claude Code: уже зарегистрирован"])
        self.machine.add("claude", {"plugin list --json": PLUGIN})
        self.assertIn("bormo уже даёт плагин", self.install("claude-code")[0])
        self.assertEqual(self.status(), ["MCP в Claude Code: даёт плагин bormo@bormotograf"])
        self.assertEqual({call[0] for call in self.machine.calls("claude")}, {"plugin"})

    def test_failed_command_reported(self):
        self.machine.add("codex", code=1, said="нет прав")
        (line,) = self.install("codex")
        self.assertIn("не зарегистрирован (нет прав)", line)
        self.assertIn(f"mcp add bormo -- {self.bormo} mcp", line)

    def test_nothing_found(self):
        (line,) = self.install()
        self.assertIn("агентов с MCP не нашёл", line)
        self.assertIn("claude-code|codex", line)

    def test_status(self):
        self.machine.add("codex")
        self.machine.write(".codex/config.toml", '[mcp_servers.bormo]\ncommand = "bormo"\n')
        self.assertEqual(self.status(), ["MCP в Codex: есть"])

    def test_started_bormo_registered(self):
        """Регистрируется тот bormo, который запущен, а не найденный в PATH; нет обоих - просто bormo."""
        (self.home / ".cursor").mkdir()
        started = self.home / "своё" / "bormo"
        other = self.home / "cli.py"  # python -m bormotograf.cli
        for program, folder, expected in ((started, self.machine.bin, started), (other, self.machine.bin, self.bormo),
                                          (other, self.home, "bormo")):
            self.machine.known = {"program": program}
            self.machine.lines("agents", "--install-mcp", "cursor", PATH=str(folder))
            command = self.servers(".cursor/mcp.json")["bormo"]["command"]
            self.assertEqual(os.path.normcase(command), os.path.normcase(expected))  # расширение - из PATHEXT, .CMD
            (self.home / ".cursor" / "mcp.json").unlink()


if __name__ == "__main__":
    unittest.main()
