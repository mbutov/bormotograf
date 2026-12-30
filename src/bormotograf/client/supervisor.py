"""Связь рабочего процесса со сторожем.

Сторож - `bormotograf supervise` (native/bormotograf/src/supervise): запускает
рабочий процесс, перезапускает его при падении или зависании, держит процессы
захвата звука и возвращает микрофоны, выключенные на время фразы. Запускает его
server.py.

Рабочий процесс обращается к нему командами по локальному сокету с ключом, адрес -
в переменной BORMO_SUPERVISOR; команды описаны в control.rs. Закрыт stdin рабочего -
сторожа нет, рабочий выходит.
"""

import json
import os
import socket
import sys
import threading

WORKER_ID = "BORMO_WORKER_ID"  # метка запуска рабочего: он пишет её в server.json


def address():
    """(порт, ключ) сторожа или None - рабочий запущен без сторожа."""
    value = os.environ.get("BORMO_SUPERVISOR")
    if not value:
        return None
    port, key = value.split(":", 1)
    return int(port), key


def call(message, timeout=10):
    port, key = address()
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as conn:
        conn.sendall((json.dumps({**message, "key": key}) + "\n").encode())
        data = b""
        while not data.endswith(b"\n"):
            chunk = conn.recv(65536)
            if not chunk:
                break
            data += chunk
    answer = json.loads(data or b"{}")
    if not answer.get("ok"):
        raise OSError(answer.get("error") or "сторож не ответил")
    return answer.get("value")


def watch_stdin():
    """В рабочем процессе: закрыт stdin - сторожа нет, выйти (захваты закроет он сам)."""
    def run():
        try:
            sys.stdin.read()
        except (OSError, ValueError):
            pass
        os._exit(3)

    threading.Thread(target=run, daemon=True).start()
