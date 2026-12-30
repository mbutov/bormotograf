"""Подавитель эха помощника (`bormotograf echo`, native/bormotograf/src/voice/echo.rs) - для проверок."""

import contextlib

import numpy as np

from bormotograf.core import helper
from tests.engine import Engine

FRAME = 160  # кадр подавителя, 10 мс


def cancelled(mic, out):
    """Микрофон после нового подавителя; длина - целое число кадров FRAME."""
    return _ask("phrase", mic, out)


def recording(mic, out):
    """Дорожка микрофона записи звонка без звука собеседников, как при расшифровке файла."""
    padded = np.zeros_like(mic)
    padded[:min(len(out), len(mic))] = out[:len(mic)]
    return _ask("recording", mic, padded)


def _ask(name, mic, out):
    sound = np.concatenate([mic, out]).astype("<f4")
    with contextlib.closing(Engine([str(helper.required()), "echo"], "подавитель эха")) as echo:
        return echo.samples(f"{name} {len(sound)}", sound.tobytes())
