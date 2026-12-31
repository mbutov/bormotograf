"""Фоновый процесс (`bormotograf serve`) для проверок: настоящий, на подменных устройствах и моделях.

Проверки говорят с ним так же, как команды bormo, - через сокет из server.json.
"""

import contextlib
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

from bormotograf.core import helper
from tests import fakedevices, fakemodels, journalwriter, processtable
from tests.signals import RATE as R
from tests.signals import bursts

START_S = 20  # запуск на загруженной машине
READY_S = 1.5  # звук подменных входов начинается через столько после сборки сигналов: входы успеют открыться
ANSWER_S = 60
SETTLED_S = 0.3


def temporary(test):
    """Каталог на время теста."""
    folder = Path(tempfile.mkdtemp(prefix="bormo-test-"))
    test.addCleanup(shutil.rmtree, folder, True)
    return folder


def available():
    return bool(helper.path()) and fakedevices.supported([helper.path()])


class Daemon:
    """Фоновый процесс теста test; закроется вместе с ним.

    signals - {"mic" или "out": отсчёты 16 кГц}, extra - {то же: свойства входа из fakedevices};
    options - параметры serve; env - ещё переменные.
    """

    def __init__(self, test, signals=None, extra=None, options=(), env=None, idle_min=30, wait=True):
        self.tmp = temporary(test)
        self.home, self.journals, self.sound = (self.tmp / name for name in ("home", "journals", "audio"))
        for path in (self.home, self.journals, self.sound):
            path.mkdir()
        extra = extra or {}
        inputs = [("mic", "Гарнитура", extra.get("mic", {})), ("out", "Динамики", {"loopback": True, **extra.get("out", {})})]
        self.devices = fakedevices.FakeDevices([("out", "Динамики")], inputs, directory=self.sound).write()
        self.listeners = []
        self.start = None
        self.seconds = 0.0
        if signals:
            self.play(signals)
        self.log = self.tmp / "server.log"
        self.env = {**os.environ, "BORMO_MODELS": str(self.home), "XDG_CONFIG_HOME": str(self.home),
                    **self.devices.env, **fakemodels.env(**{fakemodels.SOUNDS: str(self.sound)}), **(env or {})}
        for name in ("BORMO_MIC", "BORMO_SPEAKER", "BORMO_ASR", "BORMO_NATIVE_APP"):
            self.env.pop(name, None)
        command = [str(helper.path()), "serve", "--version", "проверка", "--library", "нет", "--silero", "[]",
                   "--journals", str(self.journals), "--idle", str(idle_min), *map(str, options)]
        with open(self.log, "wb") as log:
            self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=log, env=self.env)
        test.addCleanup(self.close)
        if wait:
            self.info = until(self._info, START_S, self.said)

    def _info(self):
        """server.json, когда процесс его записал."""
        with contextlib.suppress(OSError, ValueError):
            return json.loads((self.home / "server.json").read_text(encoding="utf-8"))

    def play(self, signals, ready_s=READY_S, answer_at=0.0):
        """Звук входов начнётся через ready_s, общий для всех; до него - тихий шум живого микрофона.
        Ответ агента зазвучит не раньше чем через answer_at после его начала."""
        self.seconds = max(len(signal) for signal in signals.values()) / R
        self.devices.start = time.time()
        self.start = self.devices.start + ready_s
        self.devices.plays_at = self.start + answer_at
        signals = {name: np.concatenate([bursts([], ready_s, seed=9), signal]) for name, signal in signals.items()}
        for name, signal in signals.items():
            self.devices.sound(name, np.repeat(np.asarray(signal, np.float32), fakedevices.FILE_RATE // R))

    def close(self):
        """Закрытый stdin - Ctrl+C в `bormo serve --foreground`."""
        for listener in self.listeners:
            listener.close()
        self.process.stdin.close()
        try:
            self.process.wait(20)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()

    def said(self):
        """Журнал процесса."""
        return self.log.read_text(encoding="utf-8")

    def connect(self, message, key=None):
        """Соединение с отправленным запросом."""
        connection = socket.create_connection(("127.0.0.1", self.info["port"]), timeout=ANSWER_S)
        text = json.dumps({**message, "key": key or self.info["key"]}, ensure_ascii=False)
        connection.sendall(f"{text}\n".encode())
        return connection

    def call(self, cmd, **fields):
        """Ответ на запрос."""
        with self.connect({"cmd": cmd, **fields}) as connection:
            return answer(connection)

    def listen(self, *sources, **fields):
        """Подписка на источники."""
        listener = Listener(self.connect({"cmd": "listen", "sources": sources or ["mic"], **fields}))
        self.listeners.append(listener)
        return listener

    def text_with(self, samples):
        """Текст, который подменный синтез озвучит этими отсчётами 16 кГц."""
        # без цифр: распознанное "фраза 4.6" иначе сошло бы за слова ответа
        name = "say" + "x" * len(list(self.sound.glob("say*")))
        np.asarray(samples, dtype="<f4").tofile(self.sound / name)
        return f"{fakemodels.SOUND}{name}"

    def playing(self):
        """Когда начал звучать ответ, который звучит сейчас, или None."""
        for mark in (self.home / "playing").glob("now.*"):
            with contextlib.suppress(OSError, ValueError, IndexError):
                return float(mark.read_text(encoding="utf-8").split()[0])

    def journal(self, kind="mic"):
        """Каталоги журналов источников вида kind."""
        return [path for path in self.journals.iterdir() if path.name.startswith(kind)]

    def position(self, kind="mic"):
        """Время, до которого звук источника разобран, а фразы отданы."""
        for path in self.journal(kind):
            with contextlib.suppress(OSError, ValueError, KeyError):
                saved = json.loads((path / "state.json").read_text(encoding="utf-8"))
                return journalwriter.time_of(path, saved["position"])
        return 0.0

    def finish(self, *kinds):
        """Дождаться, пока весь звук входов разобран: дальше фраз не будет."""
        for kind in kinds or ["mic"]:
            until(lambda kind=kind: self.position(kind) > self.start + self.seconds + 0.8, ANSWER_S, self.said)
        # последнее событие отдано процессом, но подписчик теста мог его ещё не прочитать
        count = None
        while count != (count := sum(len(listener.events) for listener in self.listeners)):
            time.sleep(SETTLED_S)

    def processes_of(self, words):
        """Номера процессов с такими словами в команде, запущенных этим фоновым процессом."""
        own = str(self.process.pid)
        return [pid for pid, parent, _, line in processtable.processes() if words in line and str(parent) == own]

    def processes(self, command):
        """Номера процессов помощника этого теста с командой command."""
        return [pid for pid, _, _, line in processtable.processes() if f" {command} " in line and str(self.tmp) in line]


class FakeSupervisor:
    """Сторож: отдаёт захваты captures, на остальное отвечает согласием; asked - что просили."""

    KEY = "ключ"

    def __init__(self, test):
        self.captures, self.asked = [], []
        listener = socket.create_server(("127.0.0.1", 0))
        test.addCleanup(listener.close)
        self.address = f"{listener.getsockname()[1]}:{self.KEY}"
        threading.Thread(target=self._serve, args=(listener,), daemon=True).start()

    def _serve(self, listener):
        with contextlib.suppress(OSError):
            while True:
                connection, _ = listener.accept()
                with connection, connection.makefile(encoding="utf-8") as stream:
                    message = json.loads(stream.readline())
                    assert message.pop("key") == self.KEY
                    self.asked.append(message)
                    value = self.captures if message["cmd"] == "captures" else None
                    connection.sendall(json.dumps({"ok": True, "value": value}).encode() + b"\n")


class Listener:
    """Подписчик: answer - ответ на подписку, events - что пришло."""

    def __init__(self, connection):
        self.connection = connection
        self.stream = connection.makefile(encoding="utf-8")
        self.answer = json.loads(self.stream.readline() or "{}")
        connection.settimeout(None)
        self.events = []
        self.closed = threading.Event()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        with contextlib.suppress(OSError, ValueError):
            for line in self.stream:
                self.events.append(json.loads(line))
        self.closed.set()

    def wait(self, count, seconds=ANSWER_S):
        """Первые события, когда их не меньше count."""
        until(lambda: len(self.events) >= count, seconds, lambda: self.events)
        return list(self.events)

    def phrases(self):
        return [event for event in self.events if "t" in event]

    def close(self):
        with contextlib.suppress(OSError):
            self.connection.shutdown(socket.SHUT_RDWR)
        self.reader.join(5)
        assert not self.reader.is_alive(), "процесс не закрыл соединение"
        self.stream.close()
        self.connection.close()


def answer(connection):
    """Строка ответа; None - соединение закрыто без него."""
    with connection.makefile(encoding="utf-8") as stream:
        line = stream.readline()
    return json.loads(line) if line else None


def until(condition, seconds, about=lambda: ""):
    """Значение condition, когда оно станет истинным."""
    deadline = time.monotonic() + seconds
    while not (found := condition()):
        if time.monotonic() > deadline:
            raise AssertionError(f"не дождались за {seconds} с: {about()}")
        time.sleep(0.02)
    return found
