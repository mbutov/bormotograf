"""Голос Piper: синтез в помощнике (`bormotograf synth`, #233)."""

from ..core import models
from . import engine


def command(voice):
    """Команда помощника с файлами голоса voice и настройками, с которыми он обучен (Piper 1.5 - свои)."""
    files = models.voice(voice)
    inference = files.inference
    return engine.command("synth", model=files.model, tokens=files.tokens, espeak=files.data_dir,
                          noise=inference.get("noise_scale", 0.667), noise_w=inference.get("noise_w", 0.8),
                          length=inference.get("length_scale", 1.0), threads=engine.threads())
