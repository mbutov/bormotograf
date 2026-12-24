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

DECODE_GUESS_S = 60  # длительности в заголовке нет (webm, незакрытый mkv): начать с такого массива


def decode(path, index):
    """Дорожка index файла: float32, 16 кГц, моно.

    Звук пишется сразу в один массив по длительности из заголовка: список кусков и
    их склейка держали бы в памяти три копии записи (час - около 700 МБ вместо 230, #216).
    """
    import av  # не при импорте модуля: av загружается долго, а клиенту фонового процесса не нужен

    # threads=1: иначе граф фильтров заводит пул потоков по числу ядер, а освобождает его только
    # сборщик циклов Python - в фоновом процессе потоки копились сотнями (#215)
    resampler = av.AudioResampler(format="flt", layout="mono", rate=stt.RATE, threads=1)
    with av.open(str(path)) as container:
        seconds = container.duration / av.time_base if container.duration else DECODE_GUESS_S
        audio = Growing(int((seconds + 1) * stt.RATE))
        for frame in container.decode(audio=index):
            for out in resampler.resample(frame):
                audio.add(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):
            audio.add(out.to_ndarray().reshape(-1))
    del resampler
    gc.collect()  # граф фильтров - в циклических ссылках, см. tts.write_audio (#215)
    return audio.samples()


class Growing:
    """Звук, который дописывается кусками, в одном массиве float32.

    Места не хватило - массив растёт в полтора раза; оказался вдвое больше звука
    (длительность в заголовке завышена) - отдаётся копия по размеру.
    """

    def __init__(self, capacity):
        self.data = np.empty(max(capacity, 1), dtype=np.float32)
        self.size = 0

    def add(self, chunk):
        """Дописать кусок звука в конец."""
        end = self.size + len(chunk)
        if end > len(self.data):
            grown = np.empty(max(end, len(self.data) * 3 // 2), dtype=np.float32)
            grown[:self.size] = self.data[:self.size]
            self.data = grown
        self.data[self.size:end] = chunk
        self.size = end

    def samples(self):
        """Весь записанный звук."""
        if self.size < len(self.data) // 2:
            return self.data[:self.size].copy()
        return self.data[:self.size]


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
