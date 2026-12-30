"""Синтез русской речи.

По умолчанию - голоса Piper, их синтезирует помощник (piper.py). Silero
(`--engine silero`, голоса xenia, baya, kseniya, aidar, eugene) звучит лучше,
но требует torch (ставится при первом использовании) и под лицензией
CC BY-NC-SA 4.0 - только некоммерческое использование; его синтезирует свой
процесс Python (silero.py).
"""

import wave
from pathlib import Path

import numpy as np

from ..core import models
from . import piper, silero
from .engine import Voice
from .speech import speakable

SILERO_VOICES = models.SILERO_VOICES


def engine_text(engine, text, accentor=None):
    """Текст, который получит движок: произносимый, со знаками ударения в понятном ему виде (#242).

    Silero - ещё и с ударениями RUAccent (#240), если передан accentor.
    """
    text = speakable(text, engine)
    return accentor(text) if accentor and engine == "silero" else text


def resolve(engine=None, voice=None):
    """Движок и голос для say. Без движка - по имени голоса (голоса Silero и Piper не пересекаются).
    Голос другого движка или неизвестный - ошибка со списком голосов, а не молча голос по умолчанию."""
    if engine is None:
        engine = "silero" if voice in SILERO_VOICES else "piper"
    own = SILERO_VOICES if engine == "silero" else tuple(models.VOICES)
    if voice is None or voice in own:
        return engine, voice
    if voice in SILERO_VOICES or voice in models.VOICES:
        other = "piper" if engine == "silero" else "silero"
        raise SystemExit(f"голос {voice} - у движка {other}, а не {engine}: --engine {other} или без --engine")
    raise SystemExit(f"нет голоса {voice}, есть: Piper - {', '.join(models.VOICES)}; "
                     f"Silero - {', '.join(SILERO_VOICES)}")


def voice_key(name="piper", voice=None):
    """(движок, голос) модели; голос по умолчанию назван явно: одна модель на голос."""
    if name == "silero":
        return "silero", voice if voice in SILERO_VOICES else "xenia"
    return "piper", voice or models.DEFAULT_VOICE


def engine(name="piper", voice=None):
    """Синтез голосом voice движка name; с BORMO_TEST_MODELS - подмена без модели (core/testing.py)."""
    from ..core import testing

    if testing.models_faked():
        return testing.Synth()
    name, voice = voice_key(name, voice)
    return Voice((silero if name == "silero" else piper).command(voice))


# say -o: wav пишет модуль wave, остальное - помощник (audiofile.encode, #232);
# ogg и opus - Opus 48 кГц, как голосовые Telegram и мессенджеров
ENCODED_SUFFIXES = (".ogg", ".opus", ".mp3", ".m4a")
AUDIO_SUFFIXES = (".wav", *ENCODED_SUFFIXES)  # say -o


def write_wav(path, samples, rate):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(samples, -1, 1) * 32767).astype(np.int16).tobytes())


def write_audio(path, samples, rate):
    """Файл по расширению: wav, ogg и opus (Opus), mp3, m4a (AAC)."""
    if Path(path).suffix.lower() not in ENCODED_SUFFIXES:
        return write_wav(path, samples, rate)
    from . import audiofile

    return audiofile.encode(path, samples, rate)
