"""Журнал звука: процесс захвата пишет кадры, рабочий процесс читает.

Захват звука вынесен в отдельный маленький процесс (capture.py): если рабочий
процесс упадёт, звук продолжает писаться, а новый рабочий дочитает журнал с
того места, где остановился прежний.

Журнал одного источника - каталог:

* `NNNNNN.pcm` - сегменты по SEGMENT_S секунд, 16 кГц, моно, int16;
  хранятся последние KEEP_SEGMENTS, старые удаляет писатель;
* `clock` - строки "номер_сэмпла время": раз в секунду, по ним сэмплу
  сопоставляется время по часам (общим для всех источников);
* `info.json` - имя устройства и pid процесса захвата;
* `error` - ошибка устройства, `end` - захват закончен.

Журнал - это звук разговора: он лежит в памяти (XDG_RUNTIME_DIR, tmpfs), а не
на диске, доступен только владельцу и удаляется после остановки захвата.
"""

import json
import os
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

from .stt import RATE

SEGMENT_S = 60
KEEP_SEGMENTS = 5  # последние 5 минут
SEGMENT = SEGMENT_S * RATE  # сэмплов в сегменте
CLOCK_EVERY = RATE  # отметка времени раз в секунду


def root():
    """Каталог журналов: в памяти, только для владельца."""
    base = os.environ.get("XDG_RUNTIME_DIR")
    if base and Path(base).is_dir():
        path = Path(base) / "bormotograf" / "journal"
    else:
        user = os.environ.get("USER") or os.environ.get("USERNAME") or "user"
        path = Path(tempfile.gettempdir()) / f"bormotograf-{user}" / "journal"
    path.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        os.chmod(path.parent, 0o700)
    return path


class Writer:
    """Пишет кадры источника в журнал; используется процессом захвата."""

    def __init__(self, path, name=""):
        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=True)
        (self.path / "info.json").write_text(json.dumps({"name": name, "pid": os.getpid(), "rate": RATE},
                                                        ensure_ascii=False), encoding="utf-8")
        self.count = 0  # сэмплов записано
        self.file = None
        self.clock = open(self.path / "clock", "a", encoding="utf-8")
        self.next_mark = 0

    def write(self, frame):
        pcm = (np.clip(frame, -1, 1) * 32767).astype("<i2")
        if self.count >= self.next_mark:
            # время конца кадра, который сейчас пишется
            self.clock.write(f"{self.count + len(pcm)} {time.time():.4f}\n")
            self.clock.flush()
            self.next_mark += CLOCK_EVERY
        while len(pcm):
            segment, offset = divmod(self.count, SEGMENT)
            if offset == 0 or self.file is None:
                self._open(segment)
            part = pcm[:SEGMENT - offset]
            self.file.write(part.tobytes())
            self.file.flush()
            self.count += len(part)
            pcm = pcm[len(part):]

    def _open(self, segment):
        if self.file:
            self.file.close()
        self.file = open(self.path / f"{segment:06d}.pcm", "ab")
        old = self.path / f"{segment - KEEP_SEGMENTS:06d}.pcm"
        old.unlink(missing_ok=True)

    def fail(self, error):
        self.clock.close()
        fail(self.path, error)

    def close(self):
        if self.file:
            self.file.close()
        self.clock.close()
        (self.path / "end").touch()


def fail(path, error):
    """Ошибка устройства: процесс захвата не начал писать."""
    Path(path).mkdir(parents=True, exist_ok=True)
    (Path(path) / "error").write_text(error, encoding="utf-8")


class Reader:
    """Читает журнал источника с позиции: кадры и их время по часам."""

    def __init__(self, path, position=0):
        self.path = Path(path)
        self.position = position  # следующий сэмпл
        self.marks = []  # [(сэмпл, время)]
        self.clock_offset = 0

    def _read_clock(self):
        try:
            with open(self.path / "clock", "rb") as f:
                f.seek(self.clock_offset)
                data = f.read()
        except OSError:
            return
        end = data.rfind(b"\n")  # неполная последняя строка - в следующий раз
        if end < 0:
            return
        for line in data[:end].decode().splitlines():
            index, t = line.split()
            self.marks.append((int(index), float(t)))
        self.clock_offset += end + 1
        del self.marks[:-(KEEP_SEGMENTS * SEGMENT_S + 10)]

    def time_of(self, index):
        """Время сэмпла по ближайшей отметке (между отметками - по частоте)."""
        self._read_clock()
        if not self.marks:
            return time.time()
        best = min(self.marks, key=lambda m: abs(m[0] - index))
        return best[1] + (index - best[0]) / RATE

    def read(self, max_samples=RATE):
        """Новые сэмплы после позиции (может быть пусто), float32."""
        out = []
        need = max_samples
        while need > 0:
            segment, offset = divmod(self.position, SEGMENT)
            try:
                with open(self.path / f"{segment:06d}.pcm", "rb") as f:
                    f.seek(offset * 2)
                    data = f.read(min(need, SEGMENT - offset) * 2)
            except FileNotFoundError:
                oldest = self._oldest_segment()
                if oldest is not None and oldest > segment:  # отстали дольше, чем хранится, - догнать
                    self.position = oldest * SEGMENT
                    continue
                break
            n = len(data) // 2
            if n == 0:
                break
            out.append(np.frombuffer(data[:n * 2], dtype="<i2"))
            self.position += n
            need -= n
            if offset + n < SEGMENT:
                break
        if not out:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(out).astype(np.float32) / 32768

    def audio(self, start_t, end_t):
        """Звук за [start_t, end_t] по часам, тишина там, где журнала нет (для отсева эха)."""
        self._read_clock()
        n = max(int((end_t - start_t) * RATE), 0)
        out = np.zeros(n, dtype=np.float32)
        if not self.marks or n == 0:
            return out
        base_i, base_t = min(self.marks, key=lambda m: abs(m[1] - start_t))
        first = base_i + int(round((start_t - base_t) * RATE))
        lead = max(-first, 0)
        data = Reader(self.path, max(first, 0)).read(n - lead)
        out[lead:lead + len(data)] = data[: n - lead]
        return out

    def _oldest_segment(self):
        segments = sorted(int(p.stem) for p in self.path.glob("*.pcm") if p.stem.isdigit())
        return segments[0] if segments else None

    def ended(self):
        return (self.path / "end").exists()

    def error(self):
        try:
            return (self.path / "error").read_text(encoding="utf-8")
        except OSError:
            return None

    def started(self):
        """Первый кадр записан: устройство открылось."""
        try:
            return (self.path / "clock").stat().st_size > 0
        except OSError:
            return False

    def info(self):
        try:
            return json.loads((self.path / "info.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
