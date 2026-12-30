"""Чтение файлов звука помощником (`bormotograf probe`, `decode`, native/bormotograf/src/files)."""

import json
import subprocess
import wave

import numpy as np

from bormotograf.core import helper
from tests.signals import RATE

TIMEOUT_S = 60


def tracks(path):
    """Звуковые дорожки: [{"title", "codec", "rate", "channels"}]."""
    return json.loads(_helper("probe", str(path)))["tracks"]


def decode(path, index):
    """Дорожка index: float32, 16 кГц, моно."""
    return np.frombuffer(_helper("decode", str(path), "--track", str(index), "--rate", str(RATE)), dtype="<f4")


def write_wav(path, sound):
    """Записать звук 16 кГц."""
    with wave.open(str(path), "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(RATE)
        file.writeframes((np.clip(sound, -1, 1) * 32767).astype("<i2").tobytes())


def _helper(*args):
    return subprocess.run([str(helper.required()), *args], stdin=subprocess.DEVNULL, capture_output=True,
                          timeout=TIMEOUT_S, check=True).stdout
