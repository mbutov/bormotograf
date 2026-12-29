"""MCP-сервер bormo в настройках агентов: `bormo agents --install-mcp [АГЕНТ ...]` (#179).

Регистрируется `bormo mcp` с полным путём к bormo: приложения (Claude
Desktop, Cursor, VS Code) запускаются не из терминала и PATH его не видят.

* Где у агента есть своя команда - ею: Claude Code (`claude mcp add --scope
  user`), Codex (`codex mcp add`), Gemini CLI (`gemini mcp add --scope
  user`), OpenCode (`opencode mcp add --global`), VS Code (`code --add-mcp`).
* Claude Desktop и Cursor - правкой их JSON (`mcpServers`), прежний файл - в
  backups/ каталога bormotograf; файл не читается как JSON - не трогать, а
  напечатать, что добавить.
* Уже зарегистрирован, или bormo уже даёт плагин Claude Code, расширение
  Gemini CLI или Claude Desktop - не трогать.
* Без названий агентов - во все найденные, кроме тех, где уже стоит скилл
  bormo: два описания одного и того же агенту ни к чему. Названный агент
  получает MCP и при скилле.

Агент видит новый MCP-сервер в новой сессии или после перезапуска.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from ..core import models, programs
from . import agentscan

NAME = "bormo"
COMMAND_TIMEOUT_S = 60


def program():
    """Полный путь к bormo: тот, что запущен, или из PATH; иначе просто bormo."""
    argv0 = Path(sys.argv[0]) if sys.argv and sys.argv[0] else None
    if argv0 is not None and argv0.stem == NAME:
        return str(argv0.absolute())
    return programs.which(NAME) or NAME


def _appdata():
    return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))


def _vscode_user():
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Code" / "User"
    if sys.platform == "win32":
        return _appdata() / "Code" / "User"
    return Path.home() / ".config" / "Code" / "User"


def _claude_desktop_config():
    return agentscan.desktop_dirs()[0].parent / "claude_desktop_config.json"


def _claude_code_config():
    base = Path(os.environ["CLAUDE_CONFIG_DIR"]) if os.environ.get("CLAUDE_CONFIG_DIR") else Path.home()
    return base / ".claude.json"


def _codex_config():
    base = Path(os.environ["CODEX_HOME"]) if os.environ.get("CODEX_HOME") else Path.home() / ".codex"
    return base / "config.toml"


def _opencode_configs():
    folder = Path.home() / ".config" / "opencode"
    return [folder / "opencode.json", folder / "opencode.jsonc"]


def _json(path):
    """Содержимое JSON-файла; нет файла или он пустой - {}; не JSON - None.

    BOM в начале (так сохраняет Блокнот в Windows) - не помеха (#208).
    """
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return None
    if not text.strip():
        return {}
    try:
        return json.loads(text)
    except ValueError:
        return None


# строки JSON - как есть, комментарии // и /* */ - прочь (opencode.jsonc)
JSONC_TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/', re.S)


def _jsonc(path):
    """JSON с комментариями и запятыми в конце (opencode.jsonc); не читается - None."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
        text = JSONC_TOKEN.sub(lambda m: m.group(0) if m.group(0).startswith('"') else "", text)
        return json.loads(re.sub(r",(\s*[}\]])", r"\1", text))
    except (OSError, ValueError):
        return None


def _has_key(path, section):
    data = _json(path)
    return isinstance(data, dict) and isinstance(data.get(section), dict) and NAME in data[section]


def _text_has(path, pattern):
    try:
        return re.search(pattern, Path(path).read_text(encoding="utf-8"), re.M) is not None
    except (OSError, UnicodeDecodeError):
        return False


# Агенты: название -> (как показать, есть ли он здесь, зарегистрирован ли bormo, способ)

def _present_cli(command):
    return lambda: programs.which(command) is not None


def _registered_claude_code():
    return _has_key(_claude_code_config(), "mcpServers")


def _registered_codex():
    return _text_has(_codex_config(), rf"^\[mcp_servers\.{NAME}\]")


def _registered_gemini():
    return _has_key(Path.home() / ".gemini" / "settings.json", "mcpServers")


def _registered_opencode():
    """bormo в разделе mcp настроек opencode, а не где угодно в файле (#208)."""
    for path in _opencode_configs():
        data = _jsonc(path)
        if isinstance(data, dict) and isinstance(data.get("mcp"), dict) and NAME in data["mcp"]:
            return True
    return False


def _registered_vscode():
    return _has_key(_vscode_user() / "mcp.json", "servers")


def _registered_claude_desktop():
    return _has_key(_claude_desktop_config(), "mcpServers")


def _registered_cursor():
    return _has_key(Path.home() / ".cursor" / "mcp.json", "mcpServers")


AGENTS = {
    "claude-code": ("Claude Code", _present_cli("claude"), _registered_claude_code),
    "codex": ("Codex", _present_cli("codex"), _registered_codex),
    "gemini": ("Gemini CLI", _present_cli("gemini"), _registered_gemini),
    "opencode": ("OpenCode", lambda: programs.which("opencode") is not None
                 or (Path.home() / ".config" / "opencode").is_dir(), _registered_opencode),
    "vscode": ("VS Code", _present_cli("code"), _registered_vscode),
    "claude-desktop": ("Claude Desktop", lambda: _claude_desktop_config().parent.is_dir(), _registered_claude_desktop),
    "cursor": ("Cursor", lambda: (Path.home() / ".cursor").is_dir() or programs.which("cursor") is not None,
               _registered_cursor),
}


def _given_by_extension(name):
    """bormo в агенте уже даёт плагин или расширение (в них и MCP-сервер): строка-причина или None."""
    if name == "claude-code":
        plugin = agentscan.claude_plugin()
        return f"плагин {plugin[0]}" if plugin else None
    if name == "gemini" and agentscan.gemini_extension():
        return "расширение bormo"
    if name == "claude-desktop" and agentscan.desktop_extension():
        return "расширение Бормотограф"
    return None


def _skill_dirs(name):
    """Каталоги скиллов, которые читает агент с командной строкой; у приложений скилла нет - []."""
    home = Path.home()
    shared = home / ".agents" / "skills"
    claude = Path(os.environ["CLAUDE_CONFIG_DIR"]) if os.environ.get("CLAUDE_CONFIG_DIR") else home / ".claude"
    return {"claude-code": [claude / "skills"],
            "codex": [shared, _codex_config().parent / "skills"],
            "gemini": [shared, home / ".gemini" / "skills"],
            "opencode": [shared, home / ".config" / "opencode" / "skills", claude / "skills"]}.get(name, [])


def _has_skill(name):
    return any(agentscan.is_ours(folder / NAME / "SKILL.md") for folder in _skill_dirs(name)
               if (folder / NAME / "SKILL.md").is_file())


def status():
    """Строки для `bormo agents`: MCP-сервер bormo по найденным агентам."""
    lines = []
    for name, (title, present, registered) in AGENTS.items():
        if not present():
            continue
        extension = _given_by_extension(name)
        state = f"даёт {extension}" if extension else "есть" if registered() else "нет"
        lines.append(f"MCP в {title}: {state}")
    return lines


def _run(command, title):
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=COMMAND_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"MCP в {title}: не зарегистрирован ({type(e).__name__}), вручную: {' '.join(command)}"
    if done.returncode:
        tail = (done.stderr or done.stdout).strip().splitlines()[-1:] or [f"код {done.returncode}"]
        return False, f"MCP в {title}: не зарегистрирован ({tail[0]}), вручную: {' '.join(command)}"
    return True, f"MCP в {title}: зарегистрирован"


def _backup(path):
    folder = models.home() / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{path.stem}-{time.strftime('%Y%m%d-%H%M%S')}{path.suffix}"
    shutil.copy2(path, target)
    return target


def _edit_json(path, title, section, entry):
    """Добавить bormo в section JSON-файла path: (удалось ли, строка итога)."""
    data = _json(path)
    snippet = json.dumps({section: {NAME: entry}}, ensure_ascii=False)
    if not isinstance(data, dict):
        return False, f"MCP в {title}: {agentscan.short_path(path)} не читается как JSON, не трогаю; добавьте сами: {snippet}"
    try:
        backup = _backup(path) if path.exists() else None
        servers = data.setdefault(section, {})
        if not isinstance(servers, dict):
            return False, f"MCP в {title}: в {agentscan.short_path(path)} {section} - не объект, не трогаю; добавьте: {snippet}"
        servers[NAME] = entry
        # ссылка (настройки в dotfiles) остаётся ссылкой: пишется файл, на который она ведёт;
        # права - прежние: в этих файлах лежат токены других MCP-серверов (#208)
        real = path.resolve() if path.is_symlink() else path
        real.parent.mkdir(parents=True, exist_ok=True)
        tmp = real.with_name(f"{real.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            if real.exists():
                shutil.copymode(real, tmp)
            os.replace(tmp, real)
        finally:
            tmp.unlink(missing_ok=True)
    except OSError as e:
        return False, f"MCP в {title}: не записать {agentscan.short_path(path)}: {e}"
    where = f", прежний файл - {agentscan.short_path(backup)}" if backup else ""
    return True, f"MCP в {title}: зарегистрирован в {agentscan.short_path(path)}{where}"


def _register(name, title, bormo):
    entry = {"command": bormo, "args": ["mcp"]}
    if name == "claude-code":
        return _run([programs.which("claude"), "mcp", "add", "--scope", "user", NAME, "--", bormo, "mcp"], title)
    if name == "codex":
        return _run([programs.which("codex"), "mcp", "add", NAME, "--", bormo, "mcp"], title)
    if name == "gemini":
        return _run([programs.which("gemini"), "mcp", "add", "--scope", "user", NAME, bormo, "mcp"], title)
    if name == "opencode":
        opencode = programs.which("opencode")
        if opencode is None:
            snippet = json.dumps({"mcp": {NAME: {"type": "local", "command": [bormo, "mcp"]}}}, ensure_ascii=False)
            return False, f"MCP в {title}: команды opencode нет, добавьте в opencode.json: {snippet}"
        return _run([opencode, "mcp", "add", "--global", NAME, "--", bormo, "mcp"], title)
    if name == "vscode":
        return _run([programs.which("code"), "--add-mcp", json.dumps({"name": NAME, **entry}, ensure_ascii=False)],
                    title)
    if name == "claude-desktop":
        return _edit_json(_claude_desktop_config(), title, "mcpServers", entry)
    return _edit_json(Path.home() / ".cursor" / "mcp.json", title, "mcpServers", entry)


def install(names=()):
    """Зарегистрировать MCP-сервер bormo: в названных агентах или во всех найденных. Строки итога."""
    explicit = bool(names)
    bormo = program()
    lines, changed = [], False
    for name in names or AGENTS:
        title, present, registered = AGENTS[name]
        if not present():
            if explicit:
                lines.append(f"MCP в {title}: {title} здесь не найден")
            continue
        extension = _given_by_extension(name)
        if extension:
            lines.append(f"MCP в {title}: bormo уже даёт {extension}")
            continue
        if registered():
            lines.append(f"MCP в {title}: уже зарегистрирован")
            continue
        if not explicit and _has_skill(name):
            lines.append(f"MCP в {title}: уже есть скилл bormo, MCP не нужен; всё равно поставить - "
                         f"bormo agents --install-mcp {name}")
            continue
        ok, line = _register(name, title, bormo)
        lines.append(line)
        changed |= ok
    if not lines:
        lines.append("агентов с MCP не нашёл; назвать самому - bormo agents --install-mcp "
                     + "|".join(AGENTS))
    if changed:
        lines.append(f"команда сервера: {bormo} mcp; агент увидит его в новой сессии или после перезапуска")
    return lines
