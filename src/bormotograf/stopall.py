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
PYTHON_BORMO = re.compile(r"-m\s+bormotograf\b|[/\\]bormo(tograf)?(\.exe)?(\s|$)", re.IGNORECASE)
MCP = re.compile(r"\smcp(\s|$)")


def program(exe):
    """Имя программы без каталога и .exe, строчными."""
    name = re.split(r"[/\\]", exe.strip().strip('"'))[-1].lower()
    return name.removesuffix(".exe")


def is_bormo(exe, cmdline):
    """Процесс bormo: по программе, а у Python - по скрипту или модулю в командной строке."""
    name = program(exe)
    if name in NAMES:
        return True
    return name.startswith("python") and bool(PYTHON_BORMO.search(cmdline.replace('"', "")))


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
            line = (folder / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
        except (OSError, ValueError, IndexError):  # процесс вышел, пока читали
            continue
        rows.append((int(entry.name), ppid, comm, line))
    return rows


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
             if pid not in keep and is_bormo(exe, line) and not MCP.search(line)]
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
