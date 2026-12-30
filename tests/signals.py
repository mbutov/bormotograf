"""Сигналы для проверок: "фразы" из шума и голос."""

import numpy as np

from bormotograf.voice import stt


def bursts(starts, total_s, level=0.3, length_s=0.6, seed=0):
    """Сигнал: шум-тишина и "фразы" шума с огибающей, по началам starts."""
    rng = np.random.default_rng(seed)
    out = rng.normal(0, 0.0005, int(total_s * stt.RATE)).astype(np.float32)
    for s in starts:
        a, n = int(s * stt.RATE), int(length_s * stt.RATE)
        env = np.abs(np.sin(np.linspace(0, 6 * np.pi, n))) * level  # слоги - меняющаяся громкость
        out[a:a + n] += (rng.normal(0, 1, n) * env).astype(np.float32)
    return out


def voiced(starts, total_s, f0, level=0.3, seed=0):
    """Как голос: гармоники плавающей высоты со слогами.

    Шум против шума и строго периодичный тон подавитель эха различает плохо:
    задержку эха по ним не оценить.
    """
    rng = np.random.default_rng(seed)
    n = int(total_s * stt.RATE)
    t = np.arange(n) / stt.RATE
    contour = f0 * (1 + 0.25 * np.sin(2 * np.pi * 2.3 * t + rng.uniform(0, 6)) + 0.1 * np.sin(2 * np.pi * 5.1 * t))
    phase = 2 * np.pi * np.cumsum(contour) / stt.RATE
    x = sum(np.sin(k * phase + rng.uniform(0, 6)) / k for k in range(1, 25)) + rng.normal(0, 0.05, n)
    env = np.convolve(np.abs(bursts(starts, total_s, level=1, seed=seed)), np.ones(160) / 160, mode="same")
    return (x * env * level / np.max(np.abs(x)) * 3).astype(np.float32)
