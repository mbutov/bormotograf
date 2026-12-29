"""Голос Piper: синтез в помощнике (`bormotograf synth`, #233)."""

from ..core import models
from . import engine

LETTER_S = 0.1  # срок синтеза - на байт текста: обычно буква синтезируется за миллисекунды


def command(voice):
    """Команда помощника с файлами голоса voice и настройками, с которыми он обучен (Piper 1.5 - свои)."""
    files = models.voice(voice)
    inference = files.inference
    return engine.command("synth", model=files.model, tokens=files.tokens, espeak=files.data_dir,
                          noise=inference.get("noise_scale", 0.667), noise_w=inference.get("noise_w", 0.8),
                          length=inference.get("length_scale", 1.0), threads=engine.threads())


class Piper:
    """Голос: текст, как его написали, - в звук float32 с частотой rate."""

    def __init__(self, cmd):
        self.engine = engine.Engine(cmd, "синтез", LETTER_S)
        self.rate = self.engine.value

    def __call__(self, text, speed=1.0):
        """Скорость - в запросе: одна модель на голос при любых --speed."""
        data = text.encode("utf-8", "ignore")  # суррогаты (битый ввод терминала) не читаются
        return self.engine.samples(f"say {speed} {len(data)}", data)
