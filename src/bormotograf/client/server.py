"""Клиент фонового процесса для команд, которые ещё на Python: `record`, `stop`, `update`, `report` (#236).

Сам процесс, его запуск, смена версии и остановка - у помощника (native/bormotograf/src/serve и client):
`bormotograf daemon connect` находит или запускает процесс и отдаёт его адрес и ключ.
"""

import json
import os
import socket
import sys

from ..core import helper, models

# столько фоновый процесс может открывать одно устройство: Limits.open в serve/mod.rs, закрытие захвата
# (до 5 с) и вторая попытка вдвое дольше; клиент ждёт первую строку дольше, иначе ошибка
# "устройство не открылось" до него не доходит (#133)
OPEN_WAIT_S = 60


def log_path():
    """Журнал фонового процесса: server.log в каталоге bormotograf."""
    return models.home() / "server.log"


def _connect():
    """Адрес и ключ общего процесса этой версии; None - его нет, делать самому."""
    if os.environ.get("BORMO_NO_SERVER"):
        return None
    done = helper.run("daemon", "connect")
    try:
        return helper.answer(done.stdout, done.returncode)
    except SystemExit as e:
        print(f"# {e}", file=sys.stderr)
        return None


def hold(**message):
    """Держать источники звука открытыми для записи: ({источник: каталог журнала}, соединение) или None -
    писать самому. Источники закроются вместе с соединением."""
    info = _connect()
    if info is None:
        return None
    try:
        # устройства открываются по очереди: на каждое - OPEN_WAIT_S
        wait = 10 + OPEN_WAIT_S * max(len(message.get("sources") or ()), 1)
        conn = socket.create_connection(("127.0.0.1", info["port"]), timeout=wait)
        conn.sendall((json.dumps({**message, "cmd": "listen", "raw": True, "key": info["key"]}) + "\n").encode("utf-8"))
        with conn.makefile(encoding="utf-8") as stream:
            first = json.loads(stream.readline() or "{}")
    except (OSError, ValueError):
        return None
    if not first.get("ok"):
        conn.close()
        raise SystemExit(first.get("error") or "ошибка фонового процесса")
    conn.settimeout(None)
    return first.get("paths") or {}, conn


def stop():
    """Остановить фоновый процесс и дождаться его выхода; False - он не вышел."""
    return helper.run("daemon", "stop", "--quiet").returncode == 0


def status():
    """Состояние фонового процесса строкой."""
    return helper.run("daemon", "status").stdout.decode("utf-8").strip()
