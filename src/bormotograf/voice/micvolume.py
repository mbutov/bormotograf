"""Громкость входа в системе для тихого микрофона: `--mic-gain system` (#99).

По умолчанию тихий микрофон bormo усиливает сам (stt.Segmenter с gain). С
--mic-gain system он ещё и подстраивает громкость входа в системе, как
автонастройка микрофона в Zoom и Teams: усиление до оцифровки лучше
цифрового - шум оцифровки не растёт вместе с речью, а перегруз можно убрать,
только убавив вход.

После каждой фразы - не чаще PERIOD_S: речь тише рабочего уровня
(stt.GAIN_TARGET_DB) больше чем на QUIET_DB - прибавить вход, громче на
LOUD_DB или пики у предела - убавить. Шаг - по разнице уровней, считая
громкость входа кубической, как в PulseAudio (у Windows и macOS шкала своя,
поэтому шаг ещё и ограничен: не больше STEP_UP раз за раз). Выше 100% не
поднимается: дальше - то же цифровое усиление.

Громкость общая для всех программ. Прежняя возвращается, когда микрофон
перестают слушать; если рабочий процесс упал - её возвращает сторож по
отметке в muted.json (как микрофон после say --mute-mic).

Linux и --ssh - `pactl get/set-source-volume`, Windows и macOS - API системы
(sysmute.py).
"""

import math
import queue
import re
import subprocess
import sys
import threading
import time

from ..system import mute, sysmute
from . import stt

PERIOD_S = 4.0  # подстраивать не чаще: уровень следующих фраз должен успеть показать результат
QUIET_DB = 6.0  # речь тише рабочего уровня больше чем на столько - прибавить вход
LOUD_DB = 6.0  # громче - убавить
CLIP = 0.98  # пики фразы у предела - перегруз, убавить
STEP_UP = 1.4  # громкость входа за раз - не больше чем в столько раз
STEP_DOWN = 0.8
RESTORE_TRIES, RESTORE_PAUSE_S = 3, 0.5
JOIN_S = 15  # close() ждёт поток подстройки не дольше: API громкости Windows и macOS бывает зависает
PA_NORM = 65536  # громкость PulseAudio 100%: прежняя возвращается точным числом, а не округлённым процентом


def _get(prefix, source):
    if prefix is mute.NATIVE:
        return sysmute.get_volume(source)
    out = subprocess.run(mute._pactl(prefix, "get-source-volume", source), capture_output=True, text=True,
                         timeout=10, check=True, env={**__import__("os").environ, "LC_ALL": "C"}).stdout
    found = re.search(r"(\d+) /\s*\d+%", out)
    if not found:
        raise subprocess.SubprocessError(f"pactl get-source-volume: непонятный ответ {out.strip()!r}")
    return int(found[1]) / PA_NORM


def _set(prefix, source, value):
    if prefix is mute.NATIVE:
        sysmute.set_volume(source, value)
        return
    subprocess.run(mute._pactl(prefix, "set-source-volume", source, str(round(value * PA_NORM))), check=True,
                   capture_output=True, timeout=10)


def _restore_command(prefix, source, value):
    if prefix is mute.NATIVE:
        return sysmute.volume_command(source, value)
    return mute._pactl(prefix, "set-source-volume", source, str(round(value * PA_NORM)))


def follow(volume, seg, samples):
    """Фраза нарезчика seg отрезана: её уровень речи и пик - регулятору volume (если он есть)."""
    if volume and seg is not None and seg.spoken:
        volume.observe(seg.spoken[-1][1], float(max(abs(samples.max()), abs(samples.min()))) if len(samples) else 0.0)


def step(volume, level_db, peak):
    """Новая громкость входа после фразы с уровнем речи level_db и пиком peak; None - не менять."""
    if peak >= CLIP or level_db > stt.GAIN_TARGET_DB + LOUD_DB:
        return round(volume * STEP_DOWN, 2)
    if level_db < stt.GAIN_TARGET_DB - QUIET_DB and volume < 1.0:
        factor = min(10 ** ((stt.GAIN_TARGET_DB - level_db) / 60), STEP_UP)  # кубическая шкала: дБ = 60 lg
        return min(round(volume * factor, 2), 1.0)
    return None


class SystemVolume:
    """Подстройка громкости входа одного микрофона; close() - вернуть прежнюю."""

    def __init__(self, mic=None, host=None, note=None):
        """note(text) - сказать клиентам, что громкость не подстроить (фразы идут дальше)."""
        self.note = note or (lambda text: print(f"# {text}", file=sys.stderr, flush=True))
        self.original = None
        self.jobs = queue.Queue()
        self.thread = None
        # close() и поток подстройки: после close() поток громкость не меняет, а если close() застал его
        # посреди _set, прежнюю громкость возвращает сам поток, когда _set вернётся
        self.lock = threading.Lock()
        self.closed = self.setting = False
        if not mute.supported(host):
            self.note("--mic-gain system: в этой системе громкость входа не подстроить, усиливаю только в bormo")
            return
        try:
            self.prefix, self.source = mute.target(mic, host)
            self.original = self.volume = _get(self.prefix, self.source)
        except (OSError, subprocess.SubprocessError, ValueError) as e:
            self.note(f"--mic-gain system: громкость входа не узнать, не трогаю её: {e}")
            return
        self.key = f"volume:{host or 'local'}:{self.source}"
        mute.remember(self.key, _restore_command(self.prefix, self.source, self.original))
        self.last = 0.0
        self.thread = threading.Thread(target=self._run, name="mic-volume", daemon=True)
        self.thread.start()

    def observe(self, level_db, peak):
        """Фраза отрезана: уровень её речи и пик. Подстройка - в своём потоке (pactl и ssh медленные)."""
        if self.thread and math.isfinite(level_db):
            self.jobs.put((level_db, peak))

    def _run(self):
        while True:
            job = self.jobs.get()
            if job is None:
                return
            while not self.jobs.empty():  # решает последняя фраза: остальные - до прошлой подстройки
                newer = self.jobs.get()
                if newer is None:
                    return
                job = newer
            if time.monotonic() - self.last < PERIOD_S:
                continue
            new = step(self.volume, *job)
            if new is None or abs(new - self.volume) < 0.01:
                continue
            with self.lock:
                if self.closed:
                    return
                self.setting = True
            failed = None
            try:
                _set(self.prefix, self.source, new)
            except (OSError, subprocess.SubprocessError) as e:
                failed = e
            else:
                print(f"# громкость входа {self.source}: {self.volume:.0%} -> {new:.0%} (речь {job[0]:.0f} дБ)",
                      file=sys.stderr, flush=True)
                self.volume, self.last = new, time.monotonic()
            with self.lock:
                self.setting = False
                late = self.closed
            if late:  # close() не дождался этого _set и громкость не возвращал - вернуть здесь
                self._restore()
                return
            if failed:
                self.note(f"--mic-gain system: громкость входа не изменить, дальше усиливаю только в bormo: {failed}")
                return

    def close(self):
        """Вернуть прежнюю громкость входа (с повторами: сбой ssh или pactl бывает разовым)."""
        if not self.thread:
            return
        self.jobs.put(None)
        self.thread.join(JOIN_S)
        self.thread = None
        with self.lock:
            self.closed = True
            late = self.setting
        if late:
            print("# громкость входа: система не ответила, прежнюю вернёт поток подстройки или сторож",
                  file=sys.stderr, flush=True)
            return
        self._restore()

    def _restore(self):
        """Прежняя громкость - с повторами; не вернулась - вернёт сторож по отметке в muted.json."""
        for attempt in range(RESTORE_TRIES):
            try:
                if abs(self.volume - self.original) >= 0.01:
                    _set(self.prefix, self.source, self.original)
                break
            except (OSError, subprocess.SubprocessError) as e:
                if attempt == RESTORE_TRIES - 1:
                    print(f"# громкость входа не вернулась ({self.original:.0%}), вернёт сторож: {e}",
                          file=sys.stderr, flush=True)
                    return
                time.sleep(RESTORE_PAUSE_S)
        mute.forget(self.key)
