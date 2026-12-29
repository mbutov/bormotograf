"""Что из bormo уже стоит у агентов: копии скилла, плагин Claude Code,
расширения Gemini CLI и Claude Desktop.

Нужно `bormo agents` (agents.py), регистрации MCP (mcpsetup.py) и откату
скилла при `bormo update` (update.py).
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from ..core import programs

NAME = "bormo"
SKILL_NAME = re.compile(r"^name:\s*\"?([\w-]+)\"?\s*$", re.M)


def short_path(path):
    """Путь для вывода: домашний каталог - "~", и когда он сам ссылка (/home/u -> /mnt/hdd/home/u)."""
    text = str(path)
    for home in sorted({str(Path.home().resolve()), str(Path.home())}, key=len, reverse=True):
        if text == home or text.startswith(home + os.sep):
            return "~" + text[len(home):]
    return text


def is_ours(path):
    """SKILL.md по пути path - скилл bormo (name: bormo в заголовке), а не чужой с тем же каталогом."""
    try:
        head = Path(path).read_text(encoding="utf-8").split("\n---", 2)[0]
    except (OSError, UnicodeDecodeError):
        return False
    found = SKILL_NAME.search(head)
    return bool(found) and found[1] == NAME


def claude_plugin():
    """Плагин bormo в Claude Code: (id, версия) или None; claude нет или он не ответил - None."""
    claude = programs.which("claude")
    if not claude:
        return None
    try:
        out = subprocess.run([claude, "plugin", "list", "--json"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=30, check=False).stdout
        plugins = json.loads(out or "[]")
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    for plugin in plugins if isinstance(plugins, list) else []:
        if not isinstance(plugin, dict):
            continue
        ident = str(plugin.get("id") or plugin.get("name") or "")
        if ident == NAME or ident.startswith(f"{NAME}@"):
            return ident, plugin.get("version")
    return None


def gemini_extension():
    """Версия расширения bormo в Gemini CLI, "?" - версия не читается, None - расширения нет."""
    folder = Path.home() / ".gemini" / "extensions" / NAME
    if not folder.is_dir():
        return None
    try:
        return json.loads((folder / "gemini-extension.json").read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError):
        return "?"


def desktop_dirs():
    """Каталоги расширений Claude Desktop в этой системе."""
    home = Path.home()
    if sys.platform == "darwin":
        base = home / "Library" / "Application Support" / "Claude"
    elif sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming")) / "Claude"
    else:
        base = home / ".config" / "Claude"
    return [base / "Claude Extensions"]


def desktop_extension():
    """Версия расширения Бормотограф в Claude Desktop или None."""
    for root in desktop_dirs():
        if not root.is_dir():
            continue
        for manifest in root.glob("*/manifest.json"):
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if data.get("name") == "bormotograf":
                return data.get("version") or "?"
    return None
