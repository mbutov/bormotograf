"""Отметки воспроизведения ответов агента и подсказок к записи.

Пока играет ответ (`say`, фоновый процесс), в каталоге отметок лежит now.*,
сыгранное дописывается в журнал log. По ним `chat` и фоновый процесс
отбрасывают фразы микрофона, пришедшиеся на ответ (эхо из динамиков), а
`record` сохраняет, когда во время записи звучали подсказки: расшифровка
записи выбрасывает их из дорожки собеседников (#144).
"""

import contextlib
import json
import threading
import time
from pathlib import Path

from ..core import models
from ..system import audio

LEAD = 0.3  # звук начинает играть с задержкой
TAIL = 1.0  # и доигрывает из буфера после конца передачи


def state_dir():
    """Каталог отметок: что играет сейчас (now.*), журнал сыгранного (log), очередь say (queue.*)."""
    path = models.home() / "playing"
    path.mkdir(exist_ok=True)
    return path


MARK_KEEP_S = 1.0  # пока ответ звучит, отметка продлевается так часто
MARK_SLACK_S = 5  # отметка "сейчас играет" живёт не дольше фразы и этого запаса


def play_marked(samples, rate, speaker=None, host=None, stop=None, on_start=None):
    """Играть с отметкой "сейчас играет": по ней `chat` отбрасывает эхо ответа.

    В отметке - начало и ожидаемый конец: если процесс упадёт посреди фразы,
    отметка сама перестанет действовать, а не будет глушить все фразы.
    stop - замолчать по событию (пользователь перебил); True - замолчал.
    """
    now = state_dir() / f"now.{time.time_ns()}"
    started = time.time()
    # машина - только у ответа на другой машине (#136): строку из двух чисел прежние версии
    # (фоновый процесс прежней версии, занятый звонком) читают по-прежнему
    where = f" {host}" if host else ""
    until = started + len(samples) / rate + MARK_SLACK_S
    now.write_text(f"{started} {until}{where}")
    done = threading.Event()
    keeper = threading.Thread(target=_keep_mark, args=(now, started, until, where, done), daemon=True)
    keeper.start()
    try:
        return audio.play(samples, rate, speaker, host, stop, on_start)
    finally:
        start = started
        done.set()
        keeper.join()
        now.unlink(missing_ok=True)
        with open(state_dir() / "log", "a") as log:
            log.write(f"{start} {time.time()}{where}\n")
        from ..client.server import trim

        # эху нужны последние 20 строк, а записи звонка (#144) - все ответы за неё: держать тысячи
        trim(state_dir() / "log", limit=1 << 20, keep=256 << 10)


def _keep_mark(now, started, until, where, done):
    """Ответ ещё звучит - отметка "сейчас играет" не истекает: по ssh на медленной сети или
    занятой машине ответ звучит дольше своей длины плюс MARK_SLACK_S (#224). Упал процесс -
    продлевать некому, отметка истечёт сама."""
    while not done.wait(MARK_KEEP_S):
        until = max(until, time.time() + MARK_SLACK_S)
        fresh = now.with_name(f"tmp.{now.name}")  # не now.*: читатель не увидит недописанную
        try:
            fresh.write_text(f"{started} {until}{where}")
            fresh.replace(now)
        except OSError:  # каталог отметок убрали - продлевать нечего
            return


ANY_HOST = object()


def _tail(path, count, size=8 << 10):
    """Последние count строк файла: читать журнал в мегабайт на каждую фразу незачем."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(f.tell() - size, 0))
            data = f.read()
    except OSError:  # журнала ещё нет или его как раз обрезают (Windows)
        return []
    return data.decode(errors="replace").splitlines()[-count:]


def _matches(parts, host):
    """Отметка ответа (числа и, у другой машины, её имя) - для машины host; ANY_HOST - любая."""
    if host is ANY_HOST:
        return True
    marked = parts[2] if len(parts) > 2 else None
    return marked == (host or None) or marked == "-" and not host  # "-" - вид отметки 0.12.0-dev


def _playback(host=ANY_HOST):
    """Интервалы воспроизведения ответов на машине host (по умолчанию - на любой; None - эта)."""
    intervals = []
    lines = _tail(state_dir() / "log", 20)
    for line in lines:
        parts = line.split()
        try:
            start, end = float(parts[0]), float(parts[1])
        except (ValueError, IndexError):  # недописанная строка: без неё, иначе на ней падала бы проверка каждой фразы
            continue
        if not _matches(parts, host):
            continue
        intervals.append((start, end))
    for now in state_dir().glob("now.*"):
        try:
            parts = now.read_text().split()
            start = float(parts[0])
            until = float(parts[1]) if len(parts) > 1 else start + 60  # старый вид отметки
        except (FileNotFoundError, ValueError, IndexError):
            continue
        if not _matches(parts, host):
            continue
        if until < time.time():  # процесс упал посреди фразы: отметка просрочена
            now.unlink(missing_ok=True)
            continue
        intervals.append((start, float("inf")))
    return intervals


def playback_between(start, end, host=None):
    """[(начало, конец)] ответов say на машине host, звучавших между start и end: весь журнал, а не
    последние строки, - для записи звонка (#144)."""
    try:
        lines = (state_dir() / "log").read_text().splitlines()
    except OSError:
        return []
    found = []
    for line in lines:
        parts = line.split()
        try:
            p_start, p_end = float(parts[0]), float(parts[1])
        except (ValueError, IndexError):
            continue
        if not _matches(parts, host):
            continue
        if p_end > start and p_start < end:
            found.append((p_start, p_end))
    return found


def overlaps_playback(start, end, intervals):
    """Фраза больше чем наполовину пришлась на воспроизведение (с запасом на задержку звука)."""
    overlap = sum(max(0.0, min(end, p_end + TAIL) - max(start, p_start + LEAD)) for p_start, p_end in intervals)
    return overlap > (end - start) / 2


def is_echo(start, end, host=ANY_HOST):
    """Фраза больше чем наполовину пришлась на ответ, звучавший на машине host."""
    overlap = sum(max(0.0, min(end, p_end + TAIL) - max(start, p_start + LEAD)) for p_start, p_end in _playback(host))
    return overlap > (end - start) / 2


SAID_KEEP_DAYS = 30  # отметки подсказок агента к записи: столько, сколько отпечатки голосов записи


def said_path(target):
    """Где лежат отметки подсказок агента к записи target: в каталоге bormotograf, а не рядом с ней."""
    import hashlib

    digest = hashlib.sha1(str(Path(target).resolve()).encode("utf-8")).hexdigest()[:16]
    return models.home() / "said" / f"{digest}.json"


def save_said(target, started, ended):
    """Когда во время записи звучали подсказки агента (say на этой машине): расшифровка записи
    выбросит их из дорожки собеседников - туда попадает всё, что играет на выходе (#144)."""
    intervals = playback_between(started, ended)
    folder = said_path(target).parent
    if folder.is_dir():
        old = time.time() - SAID_KEEP_DAYS * 86400
        for file in folder.glob("*.json"):
            with contextlib.suppress(OSError):
                if file.stat().st_mtime < old:
                    file.unlink()
    if not intervals:  # прежние отметки того же пути (запись перезаписали) - не этой записи
        said_path(target).unlink(missing_ok=True)
        return
    folder.mkdir(parents=True, exist_ok=True)
    models.write_json(said_path(target), {"said": [[a - started, b - started] for a, b in intervals]})


def said_in(record_path):
    """[(начало, конец)] подсказок агента от начала записи или []."""
    try:
        data = json.loads(said_path(record_path).read_text(encoding="utf-8"))
        return [(float(a), float(b)) for a, b in data["said"]]
    except (OSError, ValueError, KeyError, TypeError):
        return []
