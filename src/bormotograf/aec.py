"""Подавитель эха WebRTC AEC3 (пакет livekit, необязательный).

Вычитает из микрофона звук выхода, который микрофон слышит из динамиков.
Им пользуются фоновый процесс (hub.py, живой звук) и расшифровка записи по
дорожкам (transcribe.py).
"""

import numpy as np

from . import stt

AEC_FRAME = 160  # подавитель работает кадрами по 10 мс


def default_canceller():
    """Подавитель эха, если пакет livekit есть; иначе None - отсев по похожести громкости."""
    try:
        import livekit.rtc  # noqa: F401
    except ImportError:
        return None
    return EchoCanceller


class EchoCanceller:
    """WebRTC AEC3: вычитает звук выхода (ref) из микрофона, кадры по 10 мс."""

    def __init__(self):
        from livekit import rtc

        self.rtc = rtc
        self.apm = rtc.AudioProcessingModule(echo_cancellation=True, high_pass_filter=True)

    def _frame(self, x):
        pcm = (np.clip(x, -1, 1) * 32767).astype(np.int16)
        return self.rtc.AudioFrame(pcm.tobytes(), stt.RATE, 1, AEC_FRAME)

    def process(self, mic, ref):
        out = np.empty(len(mic), dtype=np.float32)
        for k in range(0, len(mic) - AEC_FRAME + 1, AEC_FRAME):
            self.apm.process_reverse_stream(self._frame(ref[k:k + AEC_FRAME]))
            frame = self._frame(mic[k:k + AEC_FRAME])
            self.apm.process_stream(frame)
            out[k:k + AEC_FRAME] = np.frombuffer(bytes(frame.data), dtype=np.int16) / 32768
        return out
