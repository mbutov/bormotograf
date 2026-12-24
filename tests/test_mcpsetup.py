"""MCP-сервер bormo в настройках агентов: bormo agents --install-mcp (#179)."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bormotograf.commands import agentscan, mcpsetup

SKILL = '---\nname: bormo\ndescription: тест\nmetadata:\n  version: "0.14.0"\n---\n'


@unittest.skipUnless(sys.platform.startswith("linux"), "пути настроек приложений - как в Linux")
class InstallMcpTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.programs = {}
        env = {"HOME": str(self.home), "BORMO_MODELS": str(self.home / "m")}
        for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
            env[name] = ""
        for patcher in (mock.patch.dict(os.environ, env),
                        mock.patch("shutil.which", side_effect=self.programs.get),
                        mock.patch.object(mcpsetup, "program", return_value="/opt/bin/bormo"),
                        mock.patch.object(agentscan, "claude_plugin", return_value=None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.run_calls = []
        patcher = mock.patch.object(mcpsetup.subprocess, "run", side_effect=self.fake_run)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_run(self, command, **kw):
        self.run_calls.append(command)
        return mock.Mock(returncode=0, stdout="", stderr="")

    def desktop_config(self):
        return self.home / ".config" / "Claude" / "claude_desktop_config.json"

    def test_all_found_skips_agents_with_skill(self):
        self.programs["claude"] = "/usr/bin/claude"
        skill = self.home / ".claude" / "skills" / "bormo" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(SKILL, encoding="utf-8")
        (self.home / ".cursor").mkdir()
        self.desktop_config().parent.mkdir(parents=True)
        self.desktop_config().write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}, "theme": 1}),
                                         encoding="utf-8")
        lines = mcpsetup.install()
        self.assertEqual(self.run_calls, [])  # у Claude Code уже скилл: claude mcp add не звали
        self.assertTrue(any("Claude Code: уже есть скилл" in line for line in lines), lines)
        cursor = json.loads((self.home / ".cursor" / "mcp.json").read_text(encoding="utf-8"))
        self.assertEqual(cursor["mcpServers"]["bormo"], {"command": "/opt/bin/bormo", "args": ["mcp"]})
        desktop = json.loads(self.desktop_config().read_text(encoding="utf-8"))
        self.assertEqual(set(desktop["mcpServers"]), {"other", "bormo"})  # чужое на месте
        self.assertEqual(desktop["theme"], 1)
        self.assertEqual(len(list((self.home / "m" / "backups").glob("claude_desktop_config-*.json"))), 1)
        self.assertIn("новой сессии", lines[-1])
        again = mcpsetup.install()
        self.assertEqual(sum("уже зарегистрирован" in line for line in again), 2)

    def test_named_agent_with_skill_gets_mcp_by_its_command(self):
        self.programs.update(claude="/usr/bin/claude", codex="/usr/bin/codex", code="/usr/bin/code")
        skill = self.home / ".claude" / "skills" / "bormo" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(SKILL, encoding="utf-8")
        mcpsetup.install(["claude-code", "codex", "vscode", "gemini"])
        self.assertEqual(self.run_calls[0], ["/usr/bin/claude", "mcp", "add", "--scope", "user", "bormo", "--",
                                             "/opt/bin/bormo", "mcp"])
        self.assertEqual(self.run_calls[1], ["/usr/bin/codex", "mcp", "add", "bormo", "--", "/opt/bin/bormo", "mcp"])
        self.assertEqual(self.run_calls[2][:2], ["/usr/bin/code", "--add-mcp"])
        self.assertEqual(json.loads(self.run_calls[2][2]), {"name": "bormo", "command": "/opt/bin/bormo",
                                                            "args": ["mcp"]})
        self.assertEqual(len(self.run_calls), 3)  # gemini здесь нет

    def test_unreadable_json_left_alone(self):
        config = self.home / ".cursor" / "mcp.json"
        config.parent.mkdir()
        config.write_text("{ // комментарий\n}", encoding="utf-8")
        lines = mcpsetup.install(["cursor"])
        self.assertEqual(config.read_text(encoding="utf-8"), "{ // комментарий\n}")
        self.assertTrue(any("не читается как JSON" in line and '"bormo"' in line for line in lines), lines)

    def test_keeps_mode_and_symlink(self):
        """Настройки - ссылка в dotfiles с правами 600: ссылка и права остаются, *.tmp нет (#208)."""
        real = self.home / "dotfiles" / "cursor-mcp.json"
        real.parent.mkdir()
        real.write_text(json.dumps({"mcpServers": {"other": {"env": {"TOKEN": "x"}}}}), encoding="utf-8")
        real.chmod(0o600)
        link = self.home / ".cursor" / "mcp.json"
        link.parent.mkdir()
        link.symlink_to(real)
        lines = mcpsetup.install(["cursor"])
        self.assertTrue(any("зарегистрирован" in line for line in lines), lines)
        self.assertTrue(link.is_symlink())
        data = json.loads(real.read_text(encoding="utf-8"))
        self.assertEqual(set(data["mcpServers"]), {"other", "bormo"})
        self.assertEqual(real.stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(real.parent.glob("*.tmp")) + list(link.parent.glob("*.tmp")), [])

    def test_bom_and_empty_file(self):
        """Файл с BOM (Блокнот) и пустой файл - это JSON, bormo регистрируется (#208)."""
        config = self.home / ".cursor" / "mcp.json"
        config.parent.mkdir()
        for text in ("\ufeff" + json.dumps({"mcpServers": {}}), ""):
            config.write_text(text, encoding="utf-8")
            lines = mcpsetup.install(["cursor"])
            self.assertTrue(any("зарегистрирован" in line for line in lines), lines)
            self.assertIn("bormo", json.loads(config.read_text(encoding="utf-8"))["mcpServers"])

    def test_opencode_registered_only_in_mcp_section(self):
        """opencode: "bormo" в другом разделе - не регистрация; jsonc с комментариями читается (#208)."""
        config = self.home / ".config" / "opencode" / "opencode.jsonc"
        config.parent.mkdir(parents=True)
        config.write_text('{\n  // "bormo": здесь не считается\n  "agent": {"bormo": {}},\n'
                          '  "url": "https://example.com/x",\n}\n', encoding="utf-8")
        self.assertFalse(mcpsetup._registered_opencode())
        config.write_text('{\n  /* мои серверы */\n  "mcp": {\n    "bormo": {"type": "local"},\n  },\n}\n',
                          encoding="utf-8")
        self.assertTrue(mcpsetup._registered_opencode())

    def test_registered_and_extensions_untouched(self):
        self.programs["claude"] = "/usr/bin/claude"
        (self.home / ".claude.json").write_text(json.dumps({"mcpServers": {"bormo": {}}}), encoding="utf-8")
        self.assertEqual(mcpsetup.install(["claude-code"]), ["MCP в Claude Code: уже зарегистрирован"])
        with mock.patch.object(agentscan, "claude_plugin", return_value=("bormo@bormotograf", "0.14.0")):
            self.assertIn("даёт плагин", mcpsetup.install(["claude-code"])[0])
            self.assertIn("MCP в Claude Code: даёт плагин bormo@bormotograf", mcpsetup.status())
        self.assertEqual(self.run_calls, [])

    def test_failed_command_reported(self):
        self.programs["codex"] = "/usr/bin/codex"
        with mock.patch.object(mcpsetup.subprocess, "run",
                               return_value=mock.Mock(returncode=1, stdout="", stderr="нет прав")):
            lines = mcpsetup.install(["codex"])
        self.assertIn("не зарегистрирован (нет прав)", lines[0])
        self.assertIn("codex mcp add bormo -- /opt/bin/bormo mcp", lines[0])

    def test_nothing_found(self):
        self.assertIn("агентов с MCP не нашёл", mcpsetup.install()[0])

    def test_status(self):
        self.programs["codex"] = "/usr/bin/codex"
        (self.home / ".codex").mkdir()
        (self.home / ".codex" / "config.toml").write_text('[mcp_servers.bormo]\ncommand = "bormo"\n',
                                                         encoding="utf-8")
        self.assertEqual(mcpsetup.status(), ["MCP в Codex: есть"])


class ProgramTest(unittest.TestCase):
    def test_program_is_absolute_path_of_running_bormo(self):
        with mock.patch.object(sys, "argv", ["bormo", "agents"]):
            self.assertTrue(os.path.isabs(mcpsetup.program()))
        with mock.patch.object(sys, "argv", ["/x/python", "-m"]), mock.patch("shutil.which", return_value=None):
            self.assertEqual(mcpsetup.program(), "bormo")


if __name__ == "__main__":
    unittest.main()
