"""Подмены для проверки связки целиком (tests/test_chain.py): настоящие сторож, рабочий
процесс, процессы захвата и клиенты, но без звуковых устройств и больших моделей.

BORMO_TEST_AUDIO=КАТАЛОГ - устройства из файлов:
* захват источника mic или out читает КАТАЛОГ/<источник>.f32 (float32, 48 кГц, моно)
  в темпе реального времени, потом отдаёт тишину;
* воспроизведение (say) не звучит, а длится столько же и дописывает текст
  в КАТАЛОГ/played.txt.

BORMO_TEST_MODELS=1 - распознавание отвечает "фраза <длина в секундах>",
синтез отдаёт тишину по 0.05 с на букву; и в фоновом процессе, и в командах
без него (BORMO_NO_SERVER, tests/test_blackbox.py).

В обычной работе эти переменные не заданы и подмены не действуют.
"""

import os
import time
from pathlib import Path

import numpy as np

AUDIO = "BORMO_TEST_AUDIO"
MODELS = "BORMO_TEST_MODELS"


def models_faked():
    """Подменять ли модели (BORMO_TEST_MODELS): и в фоновом процессе, и без него."""
    return bool(os.environ.get(MODELS))


def audio_dir():
    value = os.environ.get(AUDIO)
    return Path(value) if value else None


def open_device(kind, rate, block):
    """Имя и функция stop -> кадры: файл источника в темпе реального времени, дальше тишина."""
    path = audio_dir() / f"{kind}.f32"
    signal = np.fromfile(path, dtype=np.float32) if path.exists() else np.zeros(0, np.float32)

    def frames(stop):
        started = time.monotonic()
        i = 0
        while not stop.is_set():
            chunk = signal[i:i + block]
            if len(chunk) < block:
                chunk = np.concatenate([chunk, np.zeros(block - len(chunk), np.float32)])
            yield chunk
            i += block
            delay = started + i / rate - time.monotonic()
            if delay > 0:
                time.sleep(delay)

    return f"test {kind}", frames


def play(samples, rate, text, stop):
    """Не звучит, а длится, как звучало бы; True - оборвано по stop."""
    with open(audio_dir() / "played.txt", "a", encoding="utf-8") as log:
        log.write((text or "").replace("\n", " ") + "\n")
    duration = len(samples) / rate
    if stop is None:
        time.sleep(duration)
        return False
    return stop.wait(duration)


class Recognizer:
    def __init__(self, model=None):
        self.model = model

    def __call__(self, samples):
        return f"фраза {len(samples) / 16000:.1f}"


class Synth:
    rate = 16000

    def __call__(self, text, speed=1.0):
        return np.zeros(int(0.05 * len(text) * self.rate), dtype=np.float32)
