"""Подавитель эха помощника (`bormotograf echo`, native/bormotograf/src/voice/echo.rs) - для проверок."""

import contextlib

import numpy as np

from bormotograf.system import native
from bormotograf.voice import engine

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
    header, data = engine.phrase(np.concatenate([mic, out]))
    command = [str(native.required()), "echo"]
    with contextlib.closing(engine.Engine(command, "подавитель эха", engine.PHRASE_BYTE_S)) as helper:
        return helper.samples(header.replace("phrase", name), data)
