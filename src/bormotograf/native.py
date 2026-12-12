"""Помощник bormo-native (пакет bormotograf-native, Rust, каталог native/): то, что требует API системы (#104).

Ставится с bormotograf в любой системе, лежит в каталоге скриптов окружения.
Каждая возможность - своя команда помощника. Сейчас она одна: звук выхода в macOS 14.2+ без BlackHole (Core Audio process
tap). Помощник пишет в stdout float32 моно с запрошенной частотой, непрерывно:
в тишине - нули. Работает, пока открыт его stdin.

Разрешение "Запись системного звука" macOS спрашивает при первом запуске у
программы, из которой запущен bormo (Terminal, приложение агента). Пока
пользователь не ответил, помощник молчит.

BORMO_NATIVE - путь к помощнику (разработка), BORMO_NATIVE=off - не брать его.
"""

import functools
import os
import shutil
import subprocess
import sys
import sysconfig
import threading
from pathlib import Path

import numpy as np

NAME = "bormo-native"
TAP_NAME = "звук выхода (process tap)"


def path():
    """Путь к помощнику или None."""
    override = os.environ.get("BORMO_NATIVE")
    if override:
        return None if override == "off" else Path(override)
    exe = NAME + (".exe" if sys.platform == "win32" else "")
    for folder in (sysconfig.get_path("scripts"), Path(sys.executable).parent):
        candidate = Path(folder) / exe
        if candidate.is_file():
            return candidate
    found = shutil.which(NAME)
    return Path(found) if found else None


@functools.cache
def tap_supported():
    """Есть помощник, и он умеет звук выхода в этой системе (macOS 14.2+)."""
    helper = path()
    if helper is None:
        return False
    try:
        return subprocess.run([str(helper), "supports", "tap"], capture_output=True, timeout=10,
                              check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


class TapRecorder:
    """Запись звука выхода помощником: как recorder() устройства soundcard (record(numframes))."""

    def __init__(self, rate):
        self.rate = rate
        self.proc = None
        self.errors = []

    def __enter__(self):
        self.proc = subprocess.Popen([str(path()), "tap", "--rate", str(self.rate)], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.drain = threading.Thread(target=self._drain, daemon=True)
        self.drain.start()
        return self

    def _drain(self):
        for raw in self.proc.stderr:
            line = raw.decode("utf-8", errors="replace").strip()
            if line:
                self.errors[:] = [*self.errors[-4:], line]
                print(line if line.startswith("#") else f"# {line}", file=sys.stderr, flush=True)

    def record(self, numframes):
        size = numframes * 4
        data = self.proc.stdout.read(size)
        if len(data) < size:
            code = self.proc.wait()
            reason = "; ".join(self.errors) or f"код выхода {code}"
            raise SystemExit(f"захват звука выхода прервался: {reason}")
        return np.frombuffer(data, dtype="<f4").astype(np.float32).reshape(-1, 1)  # (кадры, каналы), как у soundcard

    def __exit__(self, *exc):
        try:
            self.proc.stdin.close()  # закрытый stdin - сигнал помощнику закончить
        except OSError:  # помощник уже вышел: труба закрыта с той стороны
            pass
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.drain.join(1)
        self.proc.stdout.close()
        self.proc.stderr.close()
        return False


class TapDevice:
    """Звук выхода помощником - вместо loopback-устройства soundcard (name, id, isloopback, recorder)."""

    name = TAP_NAME
    id = "process-tap"
    isloopback = True

    def recorder(self, samplerate, channels=1, blocksize=None):
        if channels != 1:
            raise ValueError("помощник пишет только моно")
        return TapRecorder(samplerate)
