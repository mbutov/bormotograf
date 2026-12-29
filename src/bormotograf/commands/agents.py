"""Подключения bormo к агентам: `bormo agents`, установка скилла (#175, `--install-skill`) и
обновление после `bormo update` (#168). MCP-сервер в настройках агентов - mcpsetup.py.

Скилл лежит в самом пакете (skill/SKILL.md, в репозитории - skills/bormo):
у каждой версии bormo свой скилл, ровно под её ключи. `bormo agents`
показывает, что подключено: копии скилла в общих каталогах скиллов, плагин
Claude Code, расширение Gemini CLI, расширение Claude Desktop.

`bormo agents --update` (его запускает `bormo update` после установки новой
версии) обновляет то, что уже подключено, и ничего не ставит заново:

* копии скилла (каталог bormo с `name: bormo` в SKILL.md) со старшей
  `metadata.version` заменяются копией из пакета; более новые (разработка
  bormo) не трогаются;
* прежняя копия сохраняется в backups/ каталога bormotograf, только если её
  правили: она не совпадает со скиллом ни одного выпуска (released-skills.txt,
  #228);
* плагин Claude Code и расширение Gemini - их собственными командами
  обновления, если `claude` / `gemini` есть, иначе подсказка, что запустить;
* Claude Desktop - ссылка на новый bormotograf.mcpb: расширение ставит сам
  пользователь;
* MCP-сервер `bormo mcp` обновлён вместе с пакетом, подхватит его новая
  сессия агента.

`bormo agents --install-skill` ставит скилл из пакета, без сети и Node.js: в общий
каталог `~/.agents/skills` (Codex, OpenCode и другие агенты формата Agent
Skills) и в каталог скиллов Claude Code, если он есть и не ссылка на общий, а
плагина bormo в Claude Code нет (скилл даёт плагин). Старую копию обновляет,
как --update, свою или новее и чужой скилл с тем же именем не трогает.

Каталоги скиллов внутри проектов не трогаются: их ведут сами проекты.
"""

import hashlib
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from .. import PACKAGE_DIR
from ..core import models, programs
from . import agentscan

MCPB_URL = "https://github.com/mbutov/bormotograf/releases/latest/download/bormotograf.mcpb"
VERSION = re.compile(r"^\s*version:\s*\"?([0-9][0-9A-Za-z.+-]*)\"?\s*$", re.M)
COMMAND_TIMEOUT_S = 180  # обновление плагина или расширения: дольше не ждать
RELEASED_SKILLS = Path(__file__).with_name("released-skills.txt")
EDITED = "прежний не совпадает со скиллом выпусков bormo (правили?) - сохранён, чтобы не потерять правки: {backup}"


def _version():
    from .. import installed_version

    return installed_version()


def skill_dirs():
    """Общие каталоги скиллов агентов (не проектов): где искать копии скилла bormo."""
    home = Path.home()
    found = [home / ".agents" / "skills", home / ".claude" / "skills", home / ".config" / "opencode" / "skills",
             home / ".codex" / "skills", home / ".cursor" / "skills", home / ".gemini" / "skills",
             home / ".config" / "goose" / "skills", home / ".kiro" / "skills"]
    for variable in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        if os.environ.get(variable):
            found.append(Path(os.environ[variable]) / "skills")
    return found


def packaged_skill():
    """SKILL.md этой версии bormo: в пакете, а в исходниках - skills/bormo/SKILL.md."""
    inside = PACKAGE_DIR / "skill" / "SKILL.md"
    if inside.is_file():
        return inside
    source = PACKAGE_DIR.parents[1] / "skills" / agentscan.NAME / "SKILL.md"
    return source if source.is_file() else None


def skill_version(path):
    """metadata.version из SKILL.md или None."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    head = text.split("\n---", 2)[0] if text.startswith("---") else ""
    found = VERSION.search(head)
    return found[1] if found else None


def installed_skills():
    """[(каталог, файл SKILL.md после разворота ссылок, версия)] - копии скилла bormo, без повторов."""
    seen, found = set(), []
    for folder in skill_dirs():
        skill = folder / agentscan.NAME / "SKILL.md"
        if not skill.is_file() or not agentscan.is_ours(skill):
            continue
        real = skill.resolve()
        if real in seen:
            continue
        seen.add(real)
        found.append((folder / agentscan.NAME, real, skill_version(real)))
    return found


def is_development(real, version):
    """Скилл, который разрабатывают: версия .dev или копия лежит в git-репозитории (ниже домашнего
    каталога: сам домашний каталог бывает репозиторием настроек)."""
    if "dev" in (version or ""):
        return True
    home = Path.home().resolve()
    for parent in Path(real).resolve().parents:
        if parent == home:
            break
        if (parent / ".git").exists():
            return True
    return False


def newer_copies(target):
    """Копии скилла новее версии target, кроме разработки: [(как показать, файл, версия, правили ли)] -
    их заменяет откат `bormo update ВЕРСИЯ` (#176)."""
    return [(agentscan.short_path(folder), str(real), version, is_edited(real))
            for folder, real, version in installed_skills()
            if _parse(version) > _parse(target) and not is_development(real, version)]


def released_digests():
    """SHA-256 скиллов всех выпусков bormo."""
    try:
        lines = RELEASED_SKILLS.read_text(encoding="utf-8").splitlines()
    except OSError:
        return frozenset()
    return frozenset(line.split()[1] for line in lines if line.strip() and not line.startswith("#"))


def is_edited(skill):
    """Копию скилла правили (или поставили не из выпуска): её содержимого нет ни в одном выпуске.
    Такую перед заменой надо сохранить, а копию выпуска - незачем (#228)."""
    try:
        digest = hashlib.sha256(Path(skill).read_bytes()).hexdigest()
    except OSError:
        return True
    return digest not in released_digests()


def _parse(version):
    from .. import parse_version

    return parse_version(version or "") or ()


def _skill_now():
    """Версия скилла этой версии утилиты: у скилла своя (выпуска), у пакета между выпусками - .dev0."""
    source = packaged_skill()
    return (skill_version(source) if source else None) or _version()


def status():
    """Строки: что подключено к агентам."""
    current = _version()
    lines = [f"bormo {current}"]
    skills = installed_skills()
    if not skills:
        lines.append("скилл bormo в общих каталогах скиллов: нет, поставить - bormo agents --install-skill")
    for folder, real, version in skills:
        where = agentscan.short_path(folder)
        old = " (старше этой версии)" if _parse(version) < _parse(_skill_now()) else ""
        link = f" -> {agentscan.short_path(real.parent)}" if real.parent != folder.resolve() else ""
        lines.append(f"скилл: {where}{link}, версия {version or '?'}{old}")
    plugin = agentscan.claude_plugin()
    if plugin:
        lines.append(f"плагин Claude Code: {plugin[0]}, версия {plugin[1] or '?'}")
    gemini = agentscan.gemini_extension()
    if gemini:
        lines.append(f"расширение Gemini CLI: версия {gemini}")
    desktop = agentscan.desktop_extension()
    if desktop:
        lines.append(f"расширение Claude Desktop: версия {desktop}")
    from . import mcpsetup

    lines += mcpsetup.status()
    lines.append("MCP-сервер: bormo mcp - из этого пакета, uvx bormotograf@latest - последняя версия; "
                 "зарегистрировать в агентах - bormo agents --install-mcp")
    return lines


def _backup(skill):
    folder = models.home() / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"SKILL-{skill_version(skill) or 'unknown'}-{time.strftime('%Y%m%d-%H%M%S')}.md"
    shutil.copy2(skill, target)
    return target


def _run(command, label):
    """Обновление чужой программой: строка итога."""
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=COMMAND_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"{label}: не обновился ({type(e).__name__}), обновить вручную: {' '.join(map(str, command))}"
    if done.returncode:
        tail = (done.stderr or done.stdout).strip().splitlines()[-1:] or [f"код {done.returncode}"]
        return f"{label}: не обновился ({tail[0]}), обновить вручную: {' '.join(map(str, command))}"
    return f"{label}: обновлён"


def _refresh(folder, real, version, source, current):
    """Одна копия скилла: (строка итога, обновлена ли)."""
    where = agentscan.short_path(folder)
    if source is None:
        return f"скилл {where}: копии скилла в пакете нет, не обновлён", False
    if _parse(version) >= _parse(current):
        return f"скилл {where}: версия {version}, обновлять не нужно", False
    try:
        backup = _backup(real) if is_edited(real) else None
        tmp = real.with_name(f"SKILL.md.{os.getpid()}.tmp")
        shutil.copyfile(source, tmp)
        os.replace(tmp, real)
    except OSError as e:
        return f"скилл {where}: не обновлён: {e}", False
    line = f"скилл {where}: {version or '?'} -> {current}"
    return (f"{line}; {EDITED.format(backup=agentscan.short_path(backup))}" if backup else line), True


def _claude_dir():
    """Каталог настроек Claude Code, если он здесь есть (или claude в PATH), иначе None."""
    folder = Path(os.environ["CLAUDE_CONFIG_DIR"]) if os.environ.get("CLAUDE_CONFIG_DIR") else Path.home() / ".claude"
    return folder if folder.is_dir() or programs.which("claude") else None


def install_dirs():
    """Куда ставить скилл: [(каталог скиллов, почему)]; каталоги-ссылки на один и тот же - один раз."""
    shared = Path.home() / ".agents" / "skills"
    found = [(shared, "общий каталог: Codex, OpenCode и другие агенты")]
    claude = _claude_dir()
    if claude is not None:
        skills = claude / "skills"
        if skills.resolve() != shared.resolve():
            found.append((skills, "Claude Code"))
    return found


def install():
    """Поставить скилл из пакета агентам: строки итога."""
    source = packaged_skill()
    if source is None:
        return ["копии скилла в пакете нет: поставить нечего"]
    current = _skill_now()
    plugin = agentscan.claude_plugin()
    lines, changed = [], False
    for folder, why in install_dirs():
        if why == "Claude Code" and plugin:
            lines.append(f"Claude Code: скилл даёт плагин {plugin[0]}, в {agentscan.short_path(folder)} не ставлю")
            continue
        skill = folder / agentscan.NAME / "SKILL.md"
        where = agentscan.short_path(folder / agentscan.NAME)
        if skill.is_file():
            if not agentscan.is_ours(skill):
                lines.append(f"{where}: там другой скилл с именем {agentscan.NAME}, не трогаю")
                continue
            line, updated = _refresh(folder / agentscan.NAME, skill.resolve(), skill_version(skill), source, current)
            lines.append(line)
            changed |= updated
            continue
        if (folder / agentscan.NAME).exists():
            lines.append(f"{where}: каталог уже есть, но скилла bormo в нём нет - не трогаю")
            continue
        try:
            (folder / agentscan.NAME).mkdir(parents=True)
            shutil.copyfile(source, skill)
        except OSError as e:
            lines.append(f"{where}: не поставлен: {e}")
            continue
        lines.append(f"скилл поставлен: {where} ({why}), версия {current}")
        changed = True
    if changed:
        lines.append("агент подхватит скилл в новой сессии; дальше его обновляет bormo update")
    return lines


def update():
    """Обновить подключённое: строки итога. Ничего нового не ставит."""
    source = packaged_skill()
    current = _skill_now()
    lines, updated = [], False
    for folder, real, version in installed_skills():
        line, refreshed = _refresh(folder, real, version, source, current)
        lines.append(line)
        updated |= refreshed
    plugin = agentscan.claude_plugin()
    if plugin:
        claude = programs.which("claude")
        marketplace = plugin[0].partition("@")[2] or "bormotograf"
        _run([claude, "plugin", "marketplace", "update", marketplace], "каталог плагинов Claude Code")
        lines.append(_run([claude, "plugin", "update", plugin[0]], "плагин Claude Code"))
        updated = True
    if agentscan.gemini_extension():
        gemini = programs.which("gemini")
        lines.append(_run([gemini, "extensions", "update", agentscan.NAME], "расширение Gemini CLI") if gemini
                     else "расширение Gemini CLI: обновить - gemini extensions update bormo")
        updated = True
    desktop = agentscan.desktop_extension()
    if desktop and _parse(desktop) < _parse(current):
        lines.append(f"расширение Claude Desktop {desktop}: скачайте новое {MCPB_URL} и откройте его")
    if updated:
        lines.append("агент подхватит новый скилл и MCP-сервер в новой сессии")
    if not lines:
        lines.append("к агентам ничего не подключено, обновлять нечего")
    return lines


def run(do_update=False, install_skill=False, install_mcp=None):
    """install_mcp - None (не ставить) или список агентов ([] - все найденные)."""
    if install_mcp is not None:
        from . import mcpsetup

        lines = mcpsetup.install(install_mcp)
    else:
        lines = install() if install_skill else update() if do_update else status()
    for line in lines:
        print(line)
    return 0
