"""Звук из файлов: декодирование в 16 кГц моно, дорожки записи `bormo record`.

Любой формат, который читает ffmpeg (через PyAV). PyAV загружается при
первом чтении, а не при импорте: клиенту фонового процесса он не нужен.
"""

import gc

import numpy as np

from . import stt

# дорожки записи `bormo record`
MIC_TRACK = "микрофон"
THEM_TRACK = "собеседники"
MIX_TRACK = "вместе"


def decode(path, index):
    """Дорожка index файла: float32, 16 кГц, моно."""
    import av  # не при импорте модуля: av загружается долго, а клиенту фонового процесса не нужен

    # threads=1: иначе граф фильтров заводит пул потоков по числу ядер, а освобождает его только
    # сборщик циклов Python - в фоновом процессе потоки копились сотнями (#215)
    resampler = av.AudioResampler(format="flt", layout="mono", rate=stt.RATE, threads=1)
    parts = []
    with av.open(str(path)) as container:
        for frame in container.decode(audio=index):
            for out in resampler.resample(frame):
                parts.append(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):
            parts.append(out.to_ndarray().reshape(-1))
    del resampler
    gc.collect()  # граф фильтров - в циклических ссылках, см. tts.write_audio (#215)
    return np.concatenate(parts).astype(np.float32) if parts else np.zeros(0, dtype=np.float32)


def track_titles(path):
    """Названия звуковых дорожек файла по порядку ("" - без названия)."""
    import av

    with av.open(str(path)) as container:
        return [s.metadata.get("title", "") for s in container.streams.audio]


def load(path):
    """Звук файла: float32, 16 кГц, моно.

    Если звуковых дорожек несколько, берётся общая ("вместе"), а без неё все
    дорожки сводятся в одну.
    """
    titles = track_titles(path)
    if len(titles) <= 1:
        return decode(path, 0)
    if MIX_TRACK in titles:
        return decode(path, titles.index(MIX_TRACK))
    tracks = [decode(path, i) for i in range(len(titles))]
    mixed = np.zeros(max(len(t) for t in tracks), dtype=np.float32)
    for track in tracks:
        mixed[: len(track)] += track
    return np.clip(mixed, -1, 1)


def duration(path):
    """Длительность файла в секундах по заголовку, без декодирования."""
    import av

    with av.open(str(path)) as container:
        return (container.duration or 0) / 1_000_000
