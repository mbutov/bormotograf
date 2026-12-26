"""Синтез русской речи.

По умолчанию - голоса Piper через sherpa-onnx (без torch). Silero
(`--engine silero`, голоса xenia, baya, kseniya, aidar, eugene) звучит лучше,
но требует torch (ставится при первом использовании) и под лицензией
CC BY-NC-SA 4.0 - только некоммерческое использование.
"""

import gc
import re
import wave
from pathlib import Path

import numpy as np

from ..core import models
from .speech import speakable, stress_as_plus, without_stress
from .stt import threads

SILERO_URL = "https://models.silero.ai/models/tts/ru/v5_5_ru.pt"
SILERO_RATE = 48000
SILERO_VOICES = models.SILERO_VOICES


def _words(text, limit):
    """Кусок длиннее limit - по словам; слово длиннее limit - как есть."""
    piece = ""
    for word in text.split():
        if piece and len(piece) + 1 + len(word) > limit:
            yield piece
            piece = ""
        piece = f"{piece} {word}".strip()
    if piece:
        yield piece


def _pieces(text, limit):
    """Предложения; длиннее limit - по запятым и точкам с запятой, а что и так длиннее - по словам (#163)."""
    for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
        if len(sentence) <= limit:
            yield sentence
            continue
        for part in re.split(r"(?<=[,;:])\s+", sentence):
            yield from _words(part, limit) if len(part) > limit else [part]


def chunks(text, limit=600):
    """Текст по предложениям кусками до limit символов: синтез длинного куска - долгий и памятью."""
    parts, current = [], ""
    for sentence in _pieces(text, limit):
        if current and len(current) + 1 + len(sentence) > limit:  # +1 - пробел между ними
            parts.append(current)
            current = ""
        current = f"{current} {sentence}".strip()
    if current:
        parts.append(current)
    return parts


class Piper:
    def __init__(self, voice=models.DEFAULT_VOICE):
        import sherpa_onnx

        files = models.voice(voice)
        inference = files.inference  # настройки, с которыми голос обучен (Piper 1.5 - свои)
        config = sherpa_onnx.OfflineTtsConfig(
            model=sherpa_onnx.OfflineTtsModelConfig(
                vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                    model=str(files.model), tokens=str(files.tokens), data_dir=str(files.data_dir),
                    noise_scale=inference.get("noise_scale", 0.667), noise_scale_w=inference.get("noise_w", 0.8),
                    length_scale=inference.get("length_scale", 1.0),
                ),
                num_threads=threads(),
            ),
            max_num_sentences=1,
        )
        self._tts = sherpa_onnx.OfflineTts(config)
        self.rate = self._tts.sample_rate

    def __call__(self, text, speed=1.0):
        """Скорость - в вызове: одна модель на голос при любых --speed."""
        text = engine_text("piper", text)
        parts = [np.array(self._tts.generate(p, sid=0, speed=speed).samples, dtype=np.float32) for p in chunks(text)]
        return _join(parts, self.rate)


def silero_model():
    return models._file(models.home() / "silero-v5_5_ru.pt", SILERO_URL)


class Silero:
    def __init__(self, voice="xenia"):
        from ..system.uvtool import ensure_silero

        ensure_silero()
        import torch

        from .stress import Accentor

        path = silero_model()
        torch.set_num_threads(threads())
        self._model = torch.package.PackageImporter(str(path)).load_pickle("tts_models", "model")
        self._model.to(torch.device("cpu"))
        self.voice = voice if voice in SILERO_VOICES else "xenia"
        self.rate = SILERO_RATE
        self._stress = Accentor()

    def __call__(self, text, speed=1.0):  # скорость - только у Piper
        text = engine_text("silero", text, self._stress)
        parts = [self._model.apply_tts(text=p, speaker=self.voice, sample_rate=self.rate).numpy() for p in chunks(text)]
        return _join(parts, self.rate)


def engine_text(engine, text, accentor=None):
    """Текст, который получит движок: произносимый, со знаками ударения в понятном ему виде (#242).

    Silero - ещё и с ударениями RUAccent (#240), если передан accentor.
    """
    text = speakable(text)
    if engine != "silero":
        return without_stress(text)
    text = stress_as_plus(text)
    return accentor(text) if accentor else text


def _join(parts, rate):
    # Тишина в начале: устройство вывода просыпается и съедает первый слог.
    lead = np.zeros(int(rate * 0.15), dtype=np.float32)
    pause = np.zeros(int(rate * 0.25), dtype=np.float32)
    return np.concatenate([lead] + [x for p in parts for x in (p, pause)])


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
    name, voice = voice_key(name, voice)
    return Silero(voice) if name == "silero" else Piper(voice)


# кодек и частота по расширению: ogg/opus - голосовые Telegram и мессенджеров
ENCODERS = {".ogg": ("libopus", 48000), ".opus": ("libopus", 48000), ".mp3": ("libmp3lame", None),
            ".m4a": ("aac", None)}
AUDIO_SUFFIXES = (".wav", *ENCODERS)  # say -o


def write_wav(path, samples, rate):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(samples, -1, 1) * 32767).astype(np.int16).tobytes())


def write_audio(path, samples, rate):
    """Файл по расширению: wav, ogg и opus (Opus), mp3, m4a (AAC)."""
    suffix = Path(path).suffix.lower()
    if suffix not in ENCODERS:
        return write_wav(path, samples, rate)
    import av

    codec, out_rate = ENCODERS[suffix]
    out_rate = out_rate or rate
    pcm = (np.clip(samples, -1, 1) * 32767).astype(np.int16).reshape(1, -1)
    frame = av.AudioFrame.from_ndarray(pcm, format="s16", layout="mono")
    frame.sample_rate = rate
    with av.open(str(path), "w", format="ogg" if suffix == ".opus" else None) as container:
        stream = container.add_stream(codec, rate=out_rate, layout="mono")
        if codec == "libopus":
            stream.codec_context.bit_rate = 32000  # речь: как голосовые Telegram
        # свойства кодека - через codec_context: через поток PyAV 19.1 считает устаревшим (#161);
        # threads=1 - без пула потоков, см. audiofile.decode (#215)
        resampler = av.AudioResampler(format=stream.codec_context.format.name, layout="mono", rate=out_rate,
                                      frame_size=stream.codec_context.frame_size or None, threads=1)
        for chunk in resampler.resample(frame) + resampler.resample(None):
            container.mux(stream.encode(chunk))
        container.mux(stream.encode(None))
    # граф фильтров AudioResampler - в циклических ссылках, с ним ждут сборщика и буферы звука:
    # в фоновом процессе после сотен say -o .ogg - гигабайт (#215)
    del resampler
    gc.collect()
