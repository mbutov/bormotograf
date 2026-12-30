"""Клиент фонового процесса для команд, которые ещё на Python: `transcribe`, `record` (#236).

Сам процесс, его запуск, смена версии и остановка - у помощника (native/bormotograf/src/serve и client):
`bormotograf daemon connect` находит или запускает процесс и отдаёт его адрес и ключ. Запрос - строка
JSON с ключом, ответ - тоже строка.

Вывод процесса - в журнал (server.log). Строки о загрузке моделей клиент, пока ждёт ответа, показывает
у себя: при первом запуске процесс скачивает модели минутами, и команда без этого молчала бы (#125).
"""

import json
import os
import re
import socket
import sys
from pathlib import Path

from ..core import helper, models

MAX_FILE_S = 300  # длинные файлы распознаёт сам transcribe: не занимать очередь надолго
RELAY_S = 0.5  # пока ждёт ответа, клиент так часто смотрит журнал процесса
# столько фоновый процесс может открывать одно устройство: Limits.open в serve/mod.rs, закрытие захвата
# (до 5 с) и вторая попытка вдвое дольше; клиент ждёт первую строку дольше, иначе ошибка
# "устройство не открылось" до него не доходит (#133)
OPEN_WAIT_S = 60


def log_path():
    """Журнал фонового процесса: server.log в каталоге bormotograf."""
    return models.home() / "server.log"


class Relay:
    """Строки журнала фонового процесса о загрузке моделей и о запросе macOS, без ответа на который
    звук не начнётся (choose.rs, #255), - в stderr клиента. То же для команд помощника - client/relay.rs.

    Журнал читается с места, где он кончался при создании Relay.
    """

    SHOWN = re.compile(r"скачиваю |\s+\d+ / \d+ МБ$|# Hugging Face недоступен|# .*в кэш Hugging Face"
                       r"|# эту модель уже скачивает|# macOS ждёт ответа на запрос")

    def __init__(self, path=None, stream=None):
        self.path = Path(path or log_path())
        self.stream = stream or sys.stderr
        try:
            self.pos = self.path.stat().st_size
        except OSError:
            self.pos = 0

    def poll(self):
        try:
            with open(self.path, "rb") as log:
                size = log.seek(0, os.SEEK_END)
                self.pos = min(self.pos, size)  # журнал обрезал запуск процесса: старое не показывать
                log.seek(self.pos)
                data = log.read()
        except OSError:
            return
        end = data.rfind(b"\n")
        if end < 0:  # строка ещё пишется
            return
        self.pos += end + 1
        for line in data[:end].decode("utf-8", "replace").split("\n"):
            line = line.split("\r")[-1].rstrip()  # из строки с ходом на месте - последнее состояние
            if self.SHOWN.match(line):
                print(line, file=self.stream, flush=True)


def _call(info, message, relay):
    """Отправить запрос и дождаться ответа, показывая загрузку моделей. Ошибка соединения - OSError."""
    with socket.create_connection(("127.0.0.1", info["port"]), timeout=5) as conn:
        conn.settimeout(RELAY_S)
        conn.sendall((json.dumps({**message, "key": info["key"]}, ensure_ascii=False) + "\n").encode("utf-8"))
        data = b""
        while not data.endswith(b"\n"):
            try:
                chunk = conn.recv(65536)
            except TimeoutError:
                relay.poll()
                continue
            if not chunk:
                raise ConnectionError("фоновый процесс закрыл соединение")
            data += chunk
    return json.loads(data)


_gave_up = False  # фоновый процесс не поднялся или занят: в этой команде больше не ждать


def _connect():
    """Адрес и ключ общего процесса этой версии; None - его нет, делать самому."""
    global _gave_up
    if _gave_up or os.environ.get("BORMO_NO_SERVER"):
        return None
    done = helper.run("daemon", "connect")
    try:
        return helper.answer(done.stdout, done.returncode)
    except SystemExit as e:
        _gave_up = True
        print(f"# {e}", file=sys.stderr)
        return None


def ask(**message):
    """Результат запроса в фоновом процессе или None - делать самому."""
    info = _connect()
    if info is None:
        return None
    try:
        answer = _call(info, message, Relay())
    except (OSError, ValueError):
        return None
    if answer.get("local"):
        return None
    if not answer.get("ok"):
        raise SystemExit(answer.get("error") or "ошибка фонового процесса")
    return answer.get("value")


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
