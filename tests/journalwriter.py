"""Писатель журнала звука для тестов, где захват подменён (настоящий - помощник, src/journal).

Формат - в bormotograf/system/journal.py; что помощник пишет такой же, проверяет test_capture.py.
"""

import os
import statistics
import time
from pathlib import Path

import numpy as np

from bormotograf.core.models import write_json
from bormotograf.core.pcm import RATE
from bormotograf.system import journal


class Writer:
    """Пишет кадры источника в журнал; вместо процесса захвата."""

    def __init__(self, path, name="", rate=RATE):
        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=True)
        self.rate = rate
        self.segment = journal.SEGMENT_S * rate  # сэмплов в сегменте
        write_json(self.path / "info.json", {"name": name, "pid": os.getpid(), "rate": rate})
        self.count = 0  # сэмплов записано
        self.file = None
        self.clock = open(self.path / "clock", "a", encoding="utf-8", newline="\n")  # как у захвата
        self.next_mark = 0

    def write(self, frame, t=None):
        """Дописать кадр; t - время его конца, если источник знает его сам (--ssh, #224),
        иначе - сейчас."""
        pcm = (np.clip(frame, -1, 1) * 32767).astype("<i2")
        if self.count >= self.next_mark:
            # время конца кадра, который сейчас пишется
            self.clock.write(f"{self.count + len(pcm)} {time.time() if t is None else t:.4f}\n")
            self.clock.flush()
            self.next_mark += self.rate // journal.MARKS_PER_S
        while len(pcm):
            segment, offset = divmod(self.count, self.segment)
            if offset == 0 or self.file is None:
                self._open(segment)
            part = pcm[:self.segment - offset]
            self.file.write(part.tobytes())
            self.file.flush()
            self.count += len(part)
            pcm = pcm[len(part):]

    def _open(self, segment):
        if self.file:
            self.file.close()
        self.file = open(self.path / f"{segment:06d}.pcm", "ab")
        for old in self.path.glob("*.pcm"):  # и те, что не удалились в прошлый раз
            if old.stem.isdigit() and int(old.stem) <= segment - journal.KEEP_SEGMENTS:
                try:
                    old.unlink(missing_ok=True)
                except OSError:  # Windows: сегмент открыт читателем - в следующий раз, захват не падает
                    pass

    def note(self, text):
        """Сообщение пользователю: сменился выход, вынут микрофон."""
        with open(self.path / "notes", "a", encoding="utf-8", newline="\n") as f:
            f.write(text + "\n")

    def close(self):
        if self.file:
            self.file.close()
        self.clock.close()
        (self.path / "end").touch()


def time_of(path, index):
    """Время сэмпла index журнала path: по середине отметок рядом, как у помощника (journal/reader.rs)."""
    reader = journal.Reader(path)
    reader.refresh()
    if not reader.opened() or not reader.marks:
        return 0.0
    near = sorted(reader.marks, key=lambda mark: abs(mark[0] - index))[:40]
    return statistics.median(t - i / reader.rate for i, t in near) + index / reader.rate
