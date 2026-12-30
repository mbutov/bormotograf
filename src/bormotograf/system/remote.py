"""Звук другой машины (`--ssh`, #224): помощник bormotograf там пишет микрофон и выход с
отметками времени. Ответ на той машине играет `bormotograf answer` (audio.play).

Микрофон и выход той машины помощник (`bormotograf listen`) отдаёт блоками в
LISTEN_RATE с отметкой времени той машины. Часы двух машин сводятся по самой
малой разнице "пришло минус отмечено" за OFFSET_WINDOW_S: сеть звук только
задерживает, поэтому минимум - это расхождение часов без задержки сети, и
зависания не сдвигают время фраз. Звук поднимается до частоты журнала здесь.

Помощника на ту машину кладёт `bormotograf deliver` (native/.../deliver.rs).
"""

import collections
import shlex
import struct
import subprocess
import sys
import threading
import time

import numpy as np

from ..core import fetch
from .ssh import SSH

STOP_S = 0.5  # перебили: звук на той машине смолкает не позже (буфер устройства и сеть)
QUIT_WAIT_S = 2.0  # после закрытия stdin помощник выходит сам за столько, иначе - kill
LISTEN_RATE = 16000  # микрофон по сети: 32 КБ/с вместо 96 при частоте журнала, распознаванию хватает
OFFSET_WINDOW_S = 120  # расхождение часов двух машин - минимум за столько: дрейф часов успевает учесться
# без XDG_RUNTIME_DIR (ssh-сеанс без systemd-logind) сокет PulseAudio и PipeWire не найти:
# каталог пользователя по умолчанию, как делали parec и pacat раньше
RUNTIME_DIR = "XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

_helpers = {}  # машина -> путь помощника там, уже проверен в этом процессе
_helpers_lock = threading.Lock()


def listen_command(host, output=False):
    """Команда ssh: микрофон машины host или, с output, звук её выхода - блоками `listen`."""
    return [*SSH, host, f"{RUNTIME_DIR} {shlex.quote(helper(host))} listen --rate {LISTEN_RATE}"
            + (" --output" if output else "")]


def source_args(host, output, rate):
    """Звук машины host для захвата фонового процесса (native.capture_command)."""
    return ["remote", "--rate", str(rate), "--source-rate", str(LISTEN_RATE), "--host", host, "--",
            *listen_command(host, output)]


def frames(host, stop, output=False, rate=LISTEN_RATE, block=None):
    """(кадр float32 в rate по block сэмплов, время конца кадра по часам этой машины) с микрофона
    машины host или, с output, с её выхода; связь оборвалась - SystemExit с причиной."""
    block = block or int(rate * 0.02)
    proc = subprocess.Popen(listen_command(host, output), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    errors = _collect_errors(proc, host)
    clock, rechunk = _Clock(), _Rechunker(LISTEN_RATE, rate, block)
    try:
        while not stop.is_set():
            header = proc.stdout.read(12)
            if len(header) < 12:
                break
            end, size = struct.unpack("<dI", header)
            pcm = proc.stdout.read(size)
            if len(pcm) < size:
                break
            yield from rechunk(np.frombuffer(pcm, "<i2").astype(np.float32) / 32768, clock.local(end))
        if not stop.is_set():
            raise SystemExit(f"захват звука по ssh с {host} прервался: {_reason(proc, errors)}")
    finally:
        _close_listen(proc)


class _Clock:
    """Время этой машины по отметке той: минимум "пришло минус отмечено" за OFFSET_WINDOW_S."""

    def __init__(self):
        self.recent = collections.deque()  # (пришло, разница)

    def local(self, remote_t):
        now = time.time()
        self.recent.append((now, now - remote_t))
        while self.recent[0][0] < now - OFFSET_WINDOW_S:
            self.recent.popleft()
        return remote_t + min(d for _, d in self.recent)


class _Rechunker:
    """Блоки в частоте источника - в кадры по block сэмплов в частоте rate, со временем конца кадра."""

    def __init__(self, source_rate, rate, block):
        self.factor = rate / source_rate
        self.block = block
        self.rate = rate
        self.last = np.zeros(1, np.float32)  # последний сэмпл: стык блоков без ступеньки
        self.pending = np.zeros(0, np.float32)

    def __call__(self, samples, end_t):
        if self.factor != 1:
            joined = np.concatenate([self.last, samples])
            count = int(round(len(samples) * self.factor))
            positions = np.arange(1, count + 1) / self.factor  # в сэмплах источника от прошлого последнего
            self.last = samples[-1:]
            samples = np.interp(positions, np.arange(len(joined)), joined).astype(np.float32)
        self.pending = np.concatenate([self.pending, samples])
        whole = len(self.pending) // self.block * self.block
        for i in range(0, whole, self.block):
            left = len(self.pending) - (i + self.block)  # сэмплов позже конца этого кадра
            yield self.pending[i:i + self.block], end_t - left / self.rate
        self.pending = self.pending[whole:]


def _collect_errors(proc, host):
    """Последние строки stderr ssh и помощника: причина сбоя для клиента, а не только для журнала."""
    errors = []

    def drain():
        for raw in proc.stderr:
            line = raw.decode("utf-8", errors="replace").strip()
            if line:
                errors[:] = [*errors[-4:], line]
                print(f"# ssh {host}: {line}", file=sys.stderr, flush=True)

    threading.Thread(target=drain, daemon=True).start()
    return errors


def _reason(proc, errors):
    try:
        code = proc.wait(5)
    except subprocess.TimeoutExpired:
        code = None
    time.sleep(0.1)  # последние строки stderr
    return "; ".join(errors) or f"код выхода {code}"


def _close_listen(proc):
    """Закрыть stdin - помощник выходит сам; ssh не вышел - TERM, потом KILL (#211)."""
    for pipe in (proc.stdin, proc.stdout):
        try:
            pipe.close()
        except OSError:
            pass
    try:
        proc.wait(QUIT_WAIT_S)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def helper(host):
    """Путь помощника на машине host: при первом обращении проверить и, если надо, скопировать
    (`bormotograf deliver`)."""
    with _helpers_lock:
        if host not in _helpers:
            _helpers[host] = fetch.ask("deliver", host)["helper"]
        return _helpers[host]
