"""Процессы этого пользователя: жив ли запущенный тестом, не остались ли его помощники."""

import json
import os
import subprocess
import sys
from pathlib import Path

STILL_ACTIVE = 259  # Windows: процесс ещё не вышел
QUERY = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION


def processes():
    """[(pid, ppid, программа, командная строка)]."""
    if sys.platform == "win32":
        script = ("[Console]::OutputEncoding = [Text.Encoding]::UTF8; Get-CimInstance Win32_Process | "
                  "Select-Object ProcessId,ParentProcessId,Name,CommandLine | ConvertTo-Json -Compress")
        out = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, timeout=60,
                             check=False).stdout.decode("utf-8", errors="replace")
        return [(r["ProcessId"], r["ParentProcessId"], r["Name"] or "", r["CommandLine"] or "")
                for r in json.loads(out or "[]")]
    return _proc() if Path("/proc/self/stat").exists() else _ps()


def _proc():
    """Linux: из /proc, ps есть не везде."""
    rows = []
    for folder in Path("/proc").iterdir():
        try:
            if not folder.name.isdigit() or folder.stat().st_uid != os.getuid():
                continue
            stat = (folder / "stat").read_text(errors="replace")
            parent = int(stat[stat.rindex(")") + 2:].split()[1])  # "pid (имя) состояние ppid ..."
            line = (folder / "cmdline").read_bytes().decode(errors="replace").rstrip("\0").replace("\0", " ")
            rows.append((int(folder.name), parent, (folder / "comm").read_text(errors="replace").strip(), line))
        except (OSError, ValueError, IndexError):  # процесс вышел, пока читали
            continue
    return rows


def _ps():
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,uid=,args="], capture_output=True, text=True, errors="replace",
                         timeout=30, check=True).stdout
    rows = [line.split(None, 3) for line in out.splitlines()]
    own = [row for row in rows if len(row) == 4 and row[2] == str(os.getuid())]
    return [(int(pid), int(parent), line.split()[0], line) for pid, parent, _, line in own]


def pid_alive(pid):
    if sys.platform == "win32":
        import ctypes

        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(QUERY, False, int(pid))
        if not handle:
            return False
        code = ctypes.c_ulong()
        kernel.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel.CloseHandle(handle)
        return code.value == STILL_ACTIVE
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except OSError:  # чужой процесс - но он есть
        return True
    return True
