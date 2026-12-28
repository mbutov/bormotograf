"""Журнал звука: процесс захвата пишет кадры, рабочий процесс читает.

Захват звука вынесен в отдельный маленький процесс (capture.py): если рабочий
процесс упадёт, звук продолжает писаться, а новый рабочий дочитает журнал с
того места, где остановился прежний.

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

import bisect
import json
import os
import time
from pathlib import Path

import numpy as np

from ..core.models import write_json
from ..core.pcm import RATE

SEGMENT_S = 60
KEEP_SEGMENTS = 5  # последние 5 минут
MARKS_PER_S = 10  # отметок часов в секунду: в первые секунды их уже хватает на медиану
MARKS_FIT = 40  # по стольким отметкам рядом усредняются часы журнала
CAPTURE_RATE = 48000  # частота журнала: качество записи; распознаванию - RATE через Downsampler


class Downsampler:
    """Понижение частоты в целое число раз: фильтр против наложения и каждый factor-й отсчёт.

    Состояние между вызовами: поток режется на куски как угодно, результат тот же.
    """

    def __init__(self, factor, taps=63):
        self.factor = factor
        cutoff = 0.45 / factor  # доля частоты дискретизации, чуть ниже новой половины
        n = np.arange(taps) - (taps - 1) / 2
        h = 2 * cutoff * np.sinc(2 * cutoff * n) * np.hamming(taps)
        self.h = (h / h.sum()).astype(np.float32)
        self.tail = np.zeros(taps - 1, dtype=np.float32)
        self.count = 0  # входных отсчётов обработано

    def __call__(self, x):
        if self.factor == 1:
            return x
        if len(x) == 0:  # иначе np.convolve(valid) по одному хвосту фильтра даёт лишний сэмпл
            return np.zeros(0, dtype=np.float32)
        buf = np.concatenate([self.tail, x])
        y = np.convolve(buf, self.h, mode="valid")  # y[k] - фильтр, кончающийся на x[k]
        out = y[(-self.count) % self.factor::self.factor]  # глобальные номера, кратные factor
        self.count += len(x)
        self.tail = buf[len(buf) - (len(self.h) - 1):]
        return out.astype(np.float32)


def root():
    """Каталог журналов: только для владельца, в Linux - в памяти."""
    from ..core import models

    return models.journals()


class Writer:
    """Пишет кадры источника в журнал; используется процессом захвата."""

    def __init__(self, path, name="", rate=RATE):
        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=True)
        self.rate = rate
        self.segment = SEGMENT_S * rate  # сэмплов в сегменте
        write_json(self.path / "info.json", {"name": name, "pid": os.getpid(), "rate": rate})
        self.count = 0  # сэмплов записано
        self.file = None
        self.clock = open(self.path / "clock", "a", encoding="utf-8")
        self.next_mark = 0

    def write(self, frame, t=None):
        """Дописать кадр; t - время его конца, если источник знает его сам (--ssh, #224),
        иначе - сейчас."""
        pcm = (np.clip(frame, -1, 1) * 32767).astype("<i2")
        if self.count >= self.next_mark:
            # время конца кадра, который сейчас пишется
            self.clock.write(f"{self.count + len(pcm)} {time.time() if t is None else t:.4f}\n")
            self.clock.flush()
            self.next_mark += self.rate // MARKS_PER_S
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
            if old.stem.isdigit() and int(old.stem) <= segment - KEEP_SEGMENTS:
                try:
                    old.unlink(missing_ok=True)
                except OSError:  # Windows: сегмент открыт читателем - в следующий раз, захват не падает
                    pass

    def note(self, text):
        """Сообщение пользователю: сменился выход, вынут микрофон."""
        with open(self.path / "notes", "a", encoding="utf-8", newline="\n") as f:
            f.write(text + "\n")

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
    """Читает журнал источника с позиции: кадры и их время по часам.

    position и номера сэмплов - в частоте журнала; rate - частота, в которой
    отдавать звук (распознаванию - RATE), по умолчанию как в журнале.
    """

    def __init__(self, path, position=0, rate=None):
        self.path = Path(path)
        self.position = position  # следующий сэмпл журнала
        self.marks = []  # [(сэмпл, время)]
        self.keys = None  # (сэмплы, времена) отметок для поиска: строятся, когда пришли новые
        self.clock_offset = 0
        self.notes_offset = self._notes_size()  # сообщения до этого читателя - уже не новость
        self.wanted = rate
        self.native = None  # частота журнала: из info.json, когда захват его запишет

    def _rate(self):
        """Частота журнала известна? Захват пишет info.json, открыв устройство."""
        if self.native is None:
            rate = self.info().get("rate")
            if not rate:
                return False
            self.native = int(rate)
            self.rate = self.wanted or self.native
            self.factor = max(self.native // self.rate, 1)
            self.segment = SEGMENT_S * self.native
            self.down = Downsampler(self.factor)
        return True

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
        del self.marks[:-(KEEP_SEGMENTS * SEGMENT_S * MARKS_PER_S + MARKS_FIT)]
        self.keys = None

    def _offset(self, key, value):
        """Смещение часов журнала: время сэмпла i - offset + i / частота.

        Отметки пишутся в момент записи кадра и дрожат на 10-20 мс. По одной
        ближайшей отметке время скачет при переходе к следующей, а подавителю
        эха нужен ровный образец: смещение - медиана по MARKS_FIT отметкам
        рядом (по сэмплу key=0 или по времени key=1), частота - номинальная.
        Медиана, а не среднее: устройство в Windows отдаёт первый кадр и
        замолкает почти на секунду, пока запускается, - одна такая отметка
        сдвигала бы время на десятые доли секунды, пока не уйдёт из окна.

        Отметка не бывает раньше звука, только позже: кадр пишется после
        того, как записан. Если у более поздней отметки смещение меньше,
        прежняя опоздала, и её смещение - то меньшее. Так захват, замерший
        и догоняющий пачкой кадров (#204), не сдвигает время на десятые
        доли секунды в первые секунды, пока ровных отметок меньше половины
        окна. Первый кадр Windows - наоборот, раньше остальных: его
        отбрасывает медиана.
        """
        rate = self.native if self._rate() else RATE
        if self.keys is None:
            self.keys = ([m[0] for m in self.marks], [m[1] for m in self.marks])
        at = bisect.bisect_left(self.keys[key], value)
        near = self.marks[max(at - MARKS_FIT // 2, 0):at + MARKS_FIT // 2] or self.marks[-1:]
        raw = np.array([t - i / rate for i, t in near])
        offsets = sorted(np.minimum.accumulate(raw[::-1])[::-1].tolist())
        mid = len(offsets) // 2
        offset = offsets[mid] if len(offsets) % 2 else (offsets[mid - 1] + offsets[mid]) / 2
        return offset, rate

    def time_of(self, index):
        """Время сэмпла журнала по часам."""
        self._read_clock()
        if not self.marks:
            return time.time()
        offset, rate = self._offset(0, index)
        return offset + index / rate

    def index_of(self, t):
        """Сэмпл журнала, записанный в момент t (может быть до начала или после конца)."""
        self._read_clock()
        if not self.marks:
            return 0
        offset, rate = self._offset(1, t)
        return int(round((t - offset) * rate))

    def read(self, max_samples=RATE):
        """Новые сэмплы после позиции (может быть пусто), float32, в частоте rate."""
        if not self._rate():
            return np.zeros(0, dtype=np.float32)
        return self.down(self._read_native(max_samples * self.factor))

    def _read_native(self, max_samples):
        out = []
        need = max_samples
        while need > 0:
            segment, offset = divmod(self.position, self.segment)
            try:
                with open(self.path / f"{segment:06d}.pcm", "rb") as f:
                    f.seek(offset * 2)
                    data = f.read(min(need, self.segment - offset) * 2)
            except FileNotFoundError:
                oldest = self._oldest_segment()
                if oldest is not None and oldest > segment:  # отстали дольше, чем хранится, - догнать
                    self.position = oldest * self.segment
                    continue
                break
            n = len(data) // 2
            if n == 0:
                break
            out.append(np.frombuffer(data[:n * 2], dtype="<i2"))
            self.position += n
            need -= n
            if offset + n < self.segment:
                break
        if not out:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(out).astype(np.float32) / 32768

    def audio(self, start_t, end_t):
        """Звук за [start_t, end_t] по часам в частоте rate, тишина там, где журнала нет."""
        self._read_clock()
        if not self._rate():
            return np.zeros(max(int((end_t - start_t) * (self.wanted or RATE)), 0), dtype=np.float32)
        n = max(int((end_t - start_t) * self.rate), 0)
        if not self.marks or n == 0:
            return np.zeros(n, dtype=np.float32)
        return self.samples(self.index_of(start_t), n)

    def samples(self, first, n):
        """n сэмплов в частоте rate с сэмпла журнала first; тишина там, где журнала нет."""
        out = np.zeros(n, dtype=np.float32)
        if not self._rate() or n == 0:
            return out
        warm = len(self.down.h)  # фильтру нужно чуть-чуть звука до начала
        # окно начинается раньше журнала или в уже удалённом сегменте - там тишина, а не звук,
        # к которому перескочило бы чтение
        origin = (self._oldest_segment() or 0) * self.segment
        lead = -(min(first - origin, 0) // self.factor)
        if lead >= n:
            return out
        begin = max(first - warm, origin)
        reader = Reader(self.path, begin, self.rate)
        data = reader.read(n + warm // self.factor + 1)
        skip = (first + lead * self.factor - begin) // self.factor  # data[skip] - сэмпл out[lead]
        data = data[skip:][: n - lead]
        out[lead:lead + len(data)] = data
        return out

    def written(self):
        """Сколько сэмплов журнала (в его частоте) уже записано."""
        segments = [int(p.stem) for p in self.path.glob("*.pcm") if p.stem.isdigit()]
        if not segments or not self._rate():
            return 0
        newest = max(segments)
        try:
            size = (self.path / f"{newest:06d}.pcm").stat().st_size
        except OSError:
            return 0
        return newest * self.segment + size // 2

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
