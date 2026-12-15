"""`bormo stop`: остановить всё, что запустил bormo (#116).

По порядку: идущую запись - как `record --stop` (файл закрывается правильно),
фоновый процесс со сторожем - как `serve --stop`, потом оставшиеся процессы bormo
этого пользователя и их потомков (ffmpeg записи и т.п.): TERM, через GRACE_S - KILL.
Процесс bormo узнаётся по программе: `bormo` и `bormotograf` (скрипт в Linux,
лаунчер `.exe` в Windows; `bormotograf` - и помощник, и в Бормотограф.app), Python
со скриптом bormo или bormotograf или с `-m bormotograf.*`. Не трогает себя, своих предков (оболочку, лаунчер) и
`bormo mcp`: его запускает и держит клиент, без него у агента пропадут инструменты.
"""

import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import models

GRACE_S = 5
NAMES = ("bormo", "bormotograf")
PYTHON_ARG_OPTIONS = ("-X", "-W")  # параметры Python со значением отдельным словом


def program(exe):
    """Имя программы без каталога и .exe, строчными."""
    name = re.split(r"[/\\]", exe.strip().strip('"'))[-1].lower()
    return name.removesuffix(".exe")


def words(cmdline, exe=""):
    """Слова командной строки; в кавычках (Windows) - одним словом, без кавычек. Программа exe
    с пробелами в начале строки (macOS: ps отдаёт путь как есть) - тоже одним словом (#130)."""
    if " " in exe and cmdline.startswith(exe):
        cmdline = f'"{exe}"{cmdline[len(exe):]}'
    return [a or b for a, b in re.findall(r'"([^"]*)"|(\S+)', cmdline)]


def _python_target(args):
    """Что запускает Python: ("script", путь) или ("module", имя) и номер слова; None - ни то, ни другое.

    Смотрит только скрипт и -m, а не все слова: путь на /bormotograf среди аргументов чужой
    программы (pytest, http.server --directory) - не bormo (#130).
    """
    i = 1  # args[0] - сам Python
    while i < len(args):
        word = args[i]
        if word == "-m":
            return ("module", args[i + 1], i + 1) if i + 1 < len(args) else None
        if word.startswith("-m") and len(word) > 2:
            return ("module", word[2:], i)
        if word == "-c" or word.startswith("-c"):
            return None
        if word in PYTHON_ARG_OPTIONS:
            i += 2
            continue
        if word.startswith("-"):  # -u, -I, -X... слитно, -W... слитно
            i += 1
            continue
        return ("script", word, i)
    return None


def _bormo_word(exe, args):
    """Номер слова, после которого идёт команда bormo (chat, mcp...); None - процесс не bormo."""
    if program(exe).startswith("python"):
        target = _python_target(args)
        if target is None:
            return None
        kind, value, i = target
        if kind == "module":
            return i if value.lower() == "bormotograf" or value.lower().startswith("bormotograf.") else None
        return i if program(value) in NAMES else None
    for i, word in enumerate(args):  # bormo, bormo.exe, помощник: первое слово с этим именем
        if program(word) in NAMES:
            return i
    return None


def is_bormo(exe, cmdline):
    """Процесс bormo: по программе, а у Python - по скрипту или модулю -m."""
    name = program(exe)
    if name in NAMES:
        return True
    return name.startswith("python") and _bormo_word(exe, words(cmdline, exe)) is not None


def is_mcp(exe, cmdline):
    """bormo mcp: команда mcp - первое слово после программы, а не слово где угодно (`say ... mcp`)."""
    args = words(cmdline, exe)
    i = _bormo_word(exe, args)
    if i is None:  # программа bormo, а слова не разобрать (путь с пробелами): по слову целиком
        return bool(re.search(r"\smcp(\s|$)", cmdline))
    rest = [word for word in args[i + 1:] if not word.startswith("-")]
    return bool(rest) and rest[0] == "mcp"


def processes():
    """[(pid, ppid, программа, командная строка)] процессов этого пользователя."""
    if sys.platform == "win32":
        # процессы других пользователей без повышения прав приходят без командной строки
        script = ("[Console]::OutputEncoding = [Text.Encoding]::UTF8; Get-CimInstance Win32_Process | "
                  "Select-Object ProcessId,ParentProcessId,Name,CommandLine | ConvertTo-Json -Compress")
        out = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True,
                             timeout=60, check=False).stdout.decode("utf-8", errors="replace")
        rows = json.loads(out or "[]")
        if isinstance(rows, dict):
            rows = [rows]
        return [(r["ProcessId"], r["ParentProcessId"], r["Name"] or "", r["CommandLine"] or "") for r in rows]
    if Path("/proc/self/stat").exists():
        return _proc()
    uid = str(os.getuid())

    def ps(field):
        out = subprocess.run(["ps", "-axo", f"pid=,ppid=,uid=,{field}="], capture_output=True, text=True,
                             errors="replace", timeout=30, check=False).stdout
        found = {}
        for line in out.splitlines():
            parts = line.split(None, 3)
            if len(parts) == 4 and parts[2] == uid and parts[0].isdigit() and parts[1].isdigit():
                found[int(parts[0])] = (int(parts[1]), parts[3])
        return found

    # comm - сама программа (в macOS полный путь, с пробелами), args - вся командная строка
    names, lines = ps("comm"), ps("args")
    return [(pid, ppid, exe, lines.get(pid, (0, ""))[1]) for pid, (ppid, exe) in names.items()]


def _proc():
    """Linux: процессы из /proc, без ps - в минимальных системах и образах его нет (#123)."""
    uid, rows = os.getuid(), []
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        folder = Path("/proc", entry.name)
        try:
            if entry.stat().st_uid != uid:
                continue
            stat = (folder / "stat").read_text(errors="replace")
            ppid = int(stat[stat.rindex(")") + 2:].split()[1])  # "pid (имя) состояние ppid ..."
            comm = (folder / "comm").read_text(errors="replace").strip()
            args = [a.decode(errors="replace") for a in (folder / "cmdline").read_bytes().split(b"\0") if a]
            # аргумент с пробелом (путь к Python в "/home/John Smith") - в кавычках, как в Windows (#130)
            line = " ".join(f'"{a}"' if " " in a else a for a in args)
        except (OSError, ValueError, IndexError):  # процесс вышел, пока читали
            continue
        rows.append((int(entry.name), ppid, comm, line))
    return rows


def pid_is_bormo(pid):
    """Процесс с номером pid - bormo, а не чужой, которому номер достался после умершей записи (#140).
    Не удалось узнать - считать, что bormo: лучше переспросить, чем затереть идущую запись."""
    try:
        if Path("/proc/self/stat").exists():
            folder = Path("/proc", str(pid))
            line = (folder / "cmdline").read_bytes().split(b"\0")
            args = [a.decode(errors="replace") for a in line if a]
            exe = (folder / "comm").read_text(errors="replace").strip()
            quoted = " ".join(f'"{a}"' if " " in a else a for a in args)
            return is_bormo(exe, quoted)
        for found, _ppid, exe, line in processes():
            if found == pid:
                return is_bormo(exe, line)
        return False
    except (OSError, ValueError, subprocess.SubprocessError):
        return True


def targets(table, me, spare=()):
    """Номера процессов bormo и их потомков, кроме me, его предков, bormo mcp и spare с потомками."""
    parent = {pid: ppid for pid, ppid, _, _ in table}
    children = {}
    for pid, ppid, _, _ in table:
        children.setdefault(ppid, []).append(pid)
    keep = set()
    pid = me
    while pid and pid not in keep:  # сам и предки
        keep.add(pid)
        pid = parent.get(pid)
    queue = list(spare)
    while queue:
        pid = queue.pop()
        if pid not in keep:
            keep.add(pid)
            queue.extend(children.get(pid, []))
    found = []
    queue = [pid for pid, _, exe, line in table
             if pid not in keep and is_bormo(exe, line) and not is_mcp(exe, line)]
    while queue:
        pid = queue.pop(0)
        if pid in keep or pid in found:
            continue
        found.append(pid)
        queue.extend(children.get(pid, []))
    return found


def stop_all():
    from . import record, server

    spare = []
    if record.running():
        record.request_stop()
        late = record.running()
        if late:  # файл ещё дописывается: запись закончит сама, её и её процессы не трогать
            spare.append(int(late["pid"]))
    server.stop(quiet=True)
    table = processes()
    lines = {pid: line for pid, _, _, line in table}
    pids = targets(table, os.getpid(), spare)
    for pid in pids:
        print(f"останавливаю {pid}: {lines.get(pid, '')[:200]}", file=sys.stderr)
        try:
            os.kill(pid, signal.SIGTERM)  # в Windows - сразу TerminateProcess
        except OSError:  # уже вышел или чужой
            pass
    deadline = time.monotonic() + GRACE_S
    alive = pids
    while alive and time.monotonic() < deadline:
        time.sleep(0.2)
        alive = [pid for pid in alive if models.pid_alive(pid)]
    for pid in alive:
        print(f"не вышел за {GRACE_S} с, снимаю: {pid}", file=sys.stderr)
        try:
            os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        except OSError:
            pass
    if not pids:
        print("других процессов bormo нет", file=sys.stderr)
    return 0
