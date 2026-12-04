"""Синтез русской речи.

По умолчанию - голоса Piper через sherpa-onnx (без torch). Silero
(`--engine silero`, голоса xenia, baya, kseniya, aidar, eugene) звучит лучше,
но требует `pip install bormotograf[silero]` (torch) и под лицензией
CC BY-NC-SA 4.0 - только некоммерческое использование.
"""

import re

import numpy as np

from . import models
from .stt import threads

SILERO_URL = "https://models.silero.ai/models/tts/ru/v5_5_ru.pt"
SILERO_RATE = 48000
SILERO_VOICES = ("xenia", "baya", "kseniya", "aidar", "eugene")


def chunks(text, limit=600):
    """Текст по предложениям кусками до limit символов."""
    parts, current = [], ""
    for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
        if current and len(current) + len(sentence) > limit:
            parts.append(current)
            current = ""
        current = f"{current} {sentence}".strip()
    if current:
        parts.append(current)
    return parts


class Piper:
    def __init__(self, voice=models.DEFAULT_VOICE, speed=1.0):
        import sherpa_onnx

        path = models.voice(voice)
        onnx = next(path.glob("*.onnx"))
        config = sherpa_onnx.OfflineTtsConfig(
            model=sherpa_onnx.OfflineTtsModelConfig(
                vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                    model=str(onnx), tokens=str(path / "tokens.txt"), data_dir=str(path / "espeak-ng-data"),
                ),
                num_threads=threads(),
            ),
            max_num_sentences=1,
        )
        self._tts = sherpa_onnx.OfflineTts(config)
        self.speed = speed
        self.rate = self._tts.sample_rate

    def __call__(self, text):
        parts = [np.array(self._tts.generate(p, sid=0, speed=self.speed).samples, dtype=np.float32) for p in chunks(text)]
        return _join(parts, self.rate)


class Silero:
    def __init__(self, voice="xenia"):
        try:
            import torch
        except ImportError:
            raise SystemExit("для Silero нужен torch: pip install 'bormotograf[silero]' (см. README)")
        path = models.home() / "silero-v5_5_ru.pt"
        if not path.exists():
            tmp = path.with_suffix(".part")
            models._download(SILERO_URL, tmp)
            tmp.rename(path)
        torch.set_num_threads(threads())
        self._model = torch.package.PackageImporter(str(path)).load_pickle("tts_models", "model")
        self._model.to(torch.device("cpu"))
        self.voice = voice if voice in SILERO_VOICES else "xenia"
        self.rate = SILERO_RATE

    def __call__(self, text):
        text = speakable(text)
        parts = [self._model.apply_tts(text=p, speaker=self.voice, sample_rate=self.rate).numpy() for p in chunks(text)]
        return _join(parts, self.rate)


def _join(parts, rate):
    # Тишина в начале: устройство вывода просыпается и съедает первый слог.
    lead = np.zeros(int(rate * 0.15), dtype=np.float32)
    pause = np.zeros(int(rate * 0.25), dtype=np.float32)
    return np.concatenate([lead] + [x for p in parts for x in (p, pause)])


def speakable(text):
    """Числа словами: Silero сам цифры не читает (Piper читает через espeak)."""
    try:
        from num2words import num2words
    except ImportError:
        return text

    def number(m):
        value = m.group(0).replace(",", ".")
        try:
            return num2words(float(value) if "." in value else int(value), lang="ru")
        except (ValueError, OverflowError):
            return value

    return re.sub(r"\d+(?:[.,]\d+)?", number, text)


def engine(name="piper", voice=None, speed=1.0):
    if name == "silero":
        return Silero(voice or "xenia")
    return Piper(voice or models.DEFAULT_VOICE, speed)
