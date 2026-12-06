"""Распознавание файлов: `bormo transcribe ФАЙЛ...`.

Любой формат, который читает ffmpeg (через PyAV, ставить ffmpeg не надо):
голосовые (ogg, m4a, mp3), записи встреч (wav, mkv, mp4). Длинная запись
режется на фразы детектором речи, каждая строка - "[ММ:СС] текст".

С --speakers строки - "[ММ:СС] Кто: текст" (см. speakers.py), расшифровка
пишется в <запись>.txt (или -o): её потом правит `bormo name`.

Запись `bormo record` с дорожками "микрофон" и "собеседники" распознаётся
по дорожкам, как `bormo live`: всё с микрофона сказал владелец компьютера
(--me), всё с выхода - собеседники (--them, а с --speakers разметка по
голосам только этой дорожки). Фразы с микрофона, повторяющие собеседника в
то же время, - эхо из динамиков, они отбрасываются.
"""

import os
import re
import sys
from pathlib import Path

import av
import numpy as np

from . import stt

# дорожки записи `bormo record`
MIC_TRACK = "микрофон"
THEM_TRACK = "собеседники"
MIX_TRACK = "вместе"
ECHO_GAP_S = 1.0  # эхо приходит почти одновременно с оригиналом


def _decode(path, index):
    resampler = av.AudioResampler(format="flt", layout="mono", rate=stt.RATE)
    parts = []
    with av.open(str(path)) as container:
        for frame in container.decode(audio=index):
            for out in resampler.resample(frame):
                parts.append(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):
            parts.append(out.to_ndarray().reshape(-1))
    return np.concatenate(parts).astype(np.float32) if parts else np.zeros(0, dtype=np.float32)


def track_titles(path):
    with av.open(str(path)) as container:
        return [s.metadata.get("title", "") for s in container.streams.audio]


def load(path):
    """Звук файла: float32, 16 кГц, моно.

    Если звуковых дорожек несколько, берётся общая ("вместе"), а без неё все
    дорожки сводятся в одну.
    """
    titles = track_titles(path)
    if len(titles) <= 1:
        return _decode(path, 0)
    if MIX_TRACK in titles:
        return _decode(path, titles.index(MIX_TRACK))
    tracks = [_decode(path, i) for i in range(len(titles))]
    mixed = np.zeros(max(len(t) for t in tracks), dtype=np.float32)
    for track in tracks:
        mixed[: len(track)] += track
    return np.clip(mixed, -1, 1)


def stamp(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"


def lower_priority():
    """Долгая работа не мешает остальному на машине."""
    if sys.platform == "win32":
        import ctypes

        kernel = ctypes.windll.kernel32
        kernel.SetPriorityClass(kernel.GetCurrentProcess(), 0x4000)  # BELOW_NORMAL
    else:
        os.nice(10)


def phrases(samples, recognize):
    """[(начало, конец, текст)] по фразам."""
    found = []
    for start, segment in stt.split(samples):
        text = recognize(segment)
        if text:
            found.append((start, start + len(segment) / stt.RATE, text))
    return found


def _words(text):
    return set(re.findall(r"\w+", text.lower()))


def drop_echo(mine, theirs):
    """Убрать фразы микрофона, повторяющие собеседника в то же время."""
    kept = []
    for start, end, text in mine:
        words = _words(text)
        echo = any(
            s - ECHO_GAP_S < end and start < e + ECHO_GAP_S and len(words & _words(t)) * 2 >= len(words)
            for s, e, t in theirs
        )
        if words and not echo:
            kept.append((start, end, text))
    return kept


def by_tracks(path, titles, recognize, speakers, num_speakers, key, me, them):
    """Запись с дорожками микрофона и собеседников: [(начало, кто, текст)]."""
    mic = _decode(path, titles.index(MIC_TRACK))
    out = _decode(path, titles.index(THEM_TRACK))
    theirs = phrases(out, recognize)
    mine = drop_echo(phrases(mic, recognize), theirs)
    if speakers:
        from .speakers import label

        labeled = label(theirs, out, key, num_speakers)
    else:
        labeled = [(start, them, text) for start, _, text in theirs]
    return sorted([(start, me, text) for start, _, text in mine] + labeled, key=lambda p: p[0])


def transcribe(paths, timestamps=True, speakers=False, num_speakers=0, out=None, me="я", them="собеседник"):
    if out and len(paths) > 1:
        raise SystemExit("-o - только для одного файла")
    lower_priority()
    recognize = stt.Recognizer()
    for path in paths:
        path = Path(path)
        target = Path(out) if out else (Path(f"{path.stem}.txt") if speakers else None)
        key = (target or path).stem
        titles = track_titles(path)
        if MIC_TRACK in titles and THEM_TRACK in titles:
            labeled = by_tracks(path, titles, recognize, speakers, num_speakers, key, me, them)
        else:
            samples = load(path)
            found = phrases(samples, recognize)
            if speakers:
                from .speakers import label

                labeled = label(found, samples, key, num_speakers)
            else:
                labeled = [(start, None, text) for start, _, text in found]
        lines = []
        for start, who, text in labeled:
            line = f"{who}: {text}" if who else text
            lines.append(f"[{stamp(start)}] {line}" if timestamps else line)
        if target:
            target.write_text("\n".join(lines) + "\n", encoding="utf-8")
            print(f"# {path.name} -> {target}", file=sys.stderr, flush=True)
        if len(paths) > 1:
            print(f"== {path}", flush=True)
        for line in lines:
            print(line, flush=True)
