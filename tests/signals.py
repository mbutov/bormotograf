"""Сигналы для проверок: "фразы" из шума и голос."""

import numpy as np

RATE = 16000
FRAME = 480  # кадр нарезки на фразы, 30 мс


def level_db(sound):
    """Уровень звука, дБ."""
    power = float(np.mean(sound * sound))
    return 10 * np.log10(power) if power > 0 else -100.0


def bursts(starts, total_s, level=0.3, length_s=0.6, seed=0):
    """Сигнал: шум-тишина и "фразы" шума с огибающей, по началам starts."""
    rng = np.random.default_rng(seed)
    out = rng.normal(0, 0.0005, int(total_s * RATE)).astype(np.float32)
    for s in starts:
        a, n = int(s * RATE), int(length_s * RATE)
        env = np.abs(np.sin(np.linspace(0, 6 * np.pi, n))) * level  # слоги - меняющаяся громкость
        out[a:a + n] += (rng.normal(0, 1, n) * env).astype(np.float32)
    return out


def voiced(starts, total_s, f0, level=0.3, seed=0):
    """Как голос: гармоники плавающей высоты со слогами.

    Шум против шума и строго периодичный тон подавитель эха различает плохо:
    задержку эха по ним не оценить.
    """
    rng = np.random.default_rng(seed)
    n = int(total_s * RATE)
    t = np.arange(n) / RATE
    contour = f0 * (1 + 0.25 * np.sin(2 * np.pi * 2.3 * t + rng.uniform(0, 6)) + 0.1 * np.sin(2 * np.pi * 5.1 * t))
    phase = 2 * np.pi * np.cumsum(contour) / RATE
    x = sum(np.sin(k * phase + rng.uniform(0, 6)) / k for k in range(1, 25)) + rng.normal(0, 0.05, n)
    env = np.convolve(np.abs(bursts(starts, total_s, level=1, seed=seed)), np.ones(160) / 160, mode="same")
    return (x * env * level / np.max(np.abs(x)) * 3).astype(np.float32)
