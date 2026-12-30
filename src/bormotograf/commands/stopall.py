"""`bormo stop`: остановить всё, что запустил bormo (#116).

По порядку: идущую запись - как `record --stop` (файл закрывается правильно),
фоновый процесс со сторожем - как `serve --stop`, потом оставшиеся процессы bormo
этого пользователя и их потомков (ffmpeg записи и т.п.): TERM, через GRACE_S - KILL.
Микрофон, который они не успели включить (say --mute-mic), и громкость входа
возвращаются. Как узнать процесс bormo - procs.py. Не трогает себя, своих предков (оболочку,
лаунчер) и `bormo mcp`: его запускает и держит клиент, без него у агента
пропадут инструменты.
"""

import os
import signal
import subprocess
import sys
import time

from ..core import helper, models
from ..system import procs

GRACE_S = 5
RESTORE_S = 60  # вернуть микрофоны: по ssh к выключенной машине - долгий отказ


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
             if pid not in keep and procs.is_bormo(exe, line) and not procs.is_mcp(exe, line)]
    while queue:
        pid = queue.pop(0)
        if pid in keep or pid in found:
            continue
        found.append(pid)
        queue.extend(children.get(pid, []))
    return found


def _restore_microphones():
    """Включить микрофоны и вернуть громкость входа за остановленными процессами."""
    if not any((models.home() / "muted").glob("*.json")):
        return
    try:
        restored = helper.ask("input", "restore", timeout=RESTORE_S)["restored"]
    except (OSError, SystemExit, subprocess.TimeoutExpired) as e:
        print(f"микрофон не вернулся, вернёт следующий запуск bormo: {e}", file=sys.stderr)
    else:
        print(f"возвращено микрофонов (включены или с прежней громкостью): {restored}", file=sys.stderr)


def stop_all():
    from ..client import server
    from . import record

    spare = []
    if record.running():
        record.request_stop()
        late = record.running()
        if late:  # файл ещё дописывается: запись закончит сама, её и её процессы не трогать
            spare.append(int(late["pid"]))
    server.stop(quiet=True)
    table = procs.processes()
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
    _restore_microphones()
    return 0
