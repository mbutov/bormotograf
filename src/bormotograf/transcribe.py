"""Распознавание файлов: `bormo transcribe ФАЙЛ...`.

Любой формат, который читает ffmpeg (через PyAV, ставить ffmpeg не надо):
голосовые (ogg, m4a, mp3), записи встреч (wav, mkv, mp4). Длинная запись
режется на фразы детектором речи, каждая строка - "[ММ:СС] текст".

С --speakers строки - "[ММ:СС] Кто: текст" (см. speakers.py), расшифровка
пишется в <запись>.txt (или -o): её потом правит `bormo name`.
"""

import os
import sys
from pathlib import Path

import av
import numpy as np

from . import stt


def load(path):
    """Звук файла: float32, 16 кГц, моно."""
    resampler = av.AudioResampler(format="flt", layout="mono", rate=stt.RATE)
    parts = []
    with av.open(str(path)) as container:
        for frame in container.decode(audio=0):
            for out in resampler.resample(frame):
                parts.append(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):
            parts.append(out.to_ndarray().reshape(-1))
    return np.concatenate(parts).astype(np.float32) if parts else np.zeros(0, dtype=np.float32)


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


def transcribe(paths, timestamps=True, speakers=False, num_speakers=0, out=None):
    if out and len(paths) > 1:
        raise SystemExit("-o - только для одного файла")
    lower_priority()
    recognize = stt.Recognizer()
    for path in paths:
        path = Path(path)
        samples = load(path)
        phrases = []
        for start, segment in stt.split(samples):
            text = recognize(segment)
            if text:
                phrases.append((start, start + len(segment) / stt.RATE, text))
        target = Path(out) if out else (Path(f"{path.stem}.txt") if speakers else None)
        if speakers:
            from .speakers import label

            labeled = label(phrases, samples, target.stem, num_speakers)
            lines = [f"[{stamp(s)}] {who}: {text}" for s, who, text in labeled]
        else:
            lines = [f"[{stamp(s)}] {text}" if timestamps else text for s, _, text in phrases]
        if target:
            target.write_text("\n".join(lines) + "\n", encoding="utf-8")
            print(f"# {path.name} -> {target}", file=sys.stderr, flush=True)
        if len(paths) > 1:
            print(f"== {path}", flush=True)
        for line in lines:
            print(line, flush=True)
