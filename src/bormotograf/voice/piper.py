"""Голос Piper: синтез в помощнике (`bormotograf synth`, #233)."""

from ..core import models
from . import engine


def command(voice):
    """Команда помощника с файлами голоса voice и настройками, с которыми он обучен (Piper 1.5 - свои)."""
    return engine.command("synth", **models.voice(voice), threads=engine.threads())
