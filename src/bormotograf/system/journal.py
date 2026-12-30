"""Журнал звука: процесс захвата пишет, запись звонка (record) читает.

Пишет помощник (`bormotograf capture`, native/bormotograf/src/journal/mod.rs), он же и разбирает на
фразы (journal/reader.rs). Захват звука вынесен в отдельный маленький процесс: если рабочий процесс
упадёт, звук продолжает писаться, а новый рабочий дочитает журнал с того места, где остановился прежний.

Журнал одного источника - каталог:

* `NNNNNN.pcm` - сегменты по SEGMENT_S секунд, моно, int16, частота - в
  info.json (захват пишет CAPTURE_RATE: запись звонка берёт звук отсюда же);
  хранятся последние KEEP_SEGMENTS, старые удаляет писатель;
* `clock` - строки "номер_сэмпла время": MARKS_PER_S раз в секунду, по ним
  сэмплу сопоставляется время по часам (общим для всех источников);
* `info.json` - имя устройства, pid процесса захвата и частота;
* `notes` - сообщения захвата пользователю, по строке (#247);
* `error` - ошибка устройства, `end` - захват закончен.

Журнал - это звук разговора: он доступен только владельцу и удаляется после
остановки захвата. В Linux он лежит в памяти (XDG_RUNTIME_DIR, tmpfs), в
Windows и macOS, где такого каталога нет, - во временном каталоге
пользователя на диске (models.journals). Оставшийся после сбоя журнал удаляет
следующий запуск сторожа.
"""

import json
from pathlib import Path

import numpy as np

SEGMENT_S = 60
KEEP_SEGMENTS = 5  # последние 5 минут
MARKS_PER_S = 10  # отметок часов в секунду
CAPTURE_RATE = 48000  # частота журнала: качество записи


class Reader:
    """Читает журнал источника с позиции: звук и отметки времени, в частоте журнала."""

    def __init__(self, path):
        self.path = Path(path)
        self.position = 0  # следующий сэмпл журнала
        self.marks = []  # [(сэмпл, время)]
        self.clock_offset = 0
        self.notes_offset = self._notes_size()  # сообщения до этого читателя - уже не новость
        self.rate = None  # из info.json, когда захват его запишет

    def opened(self):
        """Частота журнала известна? Захват пишет info.json, открыв устройство."""
        self.rate = self.rate or self.info().get("rate")
        return bool(self.rate)

    def refresh(self):
        """Прочитать новые отметки времени."""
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

    def read(self, max_samples):
        """Новые сэмплы после позиции (может быть пусто), float32."""
        if not self.opened():
            return np.zeros(0, dtype=np.float32)
        whole = SEGMENT_S * self.rate
        out = []
        need = max_samples
        while need > 0:
            segment, offset = divmod(self.position, whole)
            try:
                with open(self.path / f"{segment:06d}.pcm", "rb") as f:
                    f.seek(offset * 2)
                    data = f.read(min(need, whole - offset) * 2)
            except FileNotFoundError:
                oldest = self._oldest_segment()
                if oldest is not None and oldest > segment:  # отстали дольше, чем хранится, - догнать
                    self.position = oldest * whole
                    continue
                break
            n = len(data) // 2
            if n == 0:
                break
            out.append(np.frombuffer(data[:n * 2], dtype="<i2"))
            self.position += n
            need -= n
            if offset + n < whole:
                break
        if not out:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(out).astype(np.float32) / 32768

    def _oldest_segment(self):
        segments = sorted(int(p.stem) for p in self.path.glob("*.pcm") if p.stem.isdigit())
        return segments[0] if segments else None

    def _notes_size(self):
        try:
            return (self.path / "notes").stat().st_size
        except OSError:
            return 0

    def notes(self):
        """Новые сообщения захвата пользователю."""
        if self._notes_size() == self.notes_offset:
            return []
        with open(self.path / "notes", "rb") as f:
            f.seek(self.notes_offset)
            lines = f.read().rpartition(b"\n")[0]
        if not lines:  # строка ещё пишется
            return []
        self.notes_offset += len(lines) + 1
        return lines.decode("utf-8").split("\n")

    def ended(self):
        return (self.path / "end").exists()

    def error(self):
        try:
            return (self.path / "error").read_text(encoding="utf-8")
        except OSError:
            return None

    def info(self):
        try:
            return json.loads((self.path / "info.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
