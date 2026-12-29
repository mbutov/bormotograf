"""Чтение файлов помощником против PyAV на эталонах tests/golden/audio (#232).

PyAV остался только в macOS (запись bormo record), там сверка и идёт: тот же
звук, та же длительность, без сдвига. Ресемплеры rubato и swr расходятся на
долю отсчёта, поэтому сигналы сравниваются после выравнивания на неё.
"""

import importlib.util
import unittest

import golden
import numpy as np

from bormotograf.voice import audiofile

AUDIO = golden.FOLDER / "audio"
RATE = 16000
# хвост добивки Matroska (DiscardPadding) помощник не отрезает: не больше кадра AAC
MAX_LENGTH_DIFF_S = 0.05
MAX_LAG_S = 0.005
MIN_CORRELATION = 0.99
MIN_CORRELATION_OPUS = 0.97  # декодеры Opus разные: libopus и встроенный в ffmpeg
# montage: перед первой правкой ffmpeg оставляет лишние 40 мс, помощник начинает точно с неё (test_audiofile)
SKIP = ("long", "screen", "montage")
FRACTIONS = np.arange(-1, 1.01, 0.05)
SEARCH_LAG = RATE // 2


def pyav_decode(path, index):
    """Дорожка файла через PyAV: float32, 16 кГц, моно - как audiofile.decode до #232."""
    import av

    resampler = av.AudioResampler(format="flt", layout="mono", rate=RATE)
    chunks = []
    with av.open(str(path)) as container:
        for frame in container.decode(audio=index):
            chunks += [out.to_ndarray().reshape(-1) for out in resampler.resample(frame)]
    chunks += [out.to_ndarray().reshape(-1) for out in resampler.resample(None)]
    return np.concatenate(chunks)


def lag_of(mine, reference):
    """Сдвиг mine относительно reference в отсчётах (взаимная корреляция через FFT)."""
    n = min(len(mine), len(reference))
    spectrum = np.fft.rfft(reference[:n], 2 * n) * np.conj(np.fft.rfft(mine[:n], 2 * n))
    correlation = np.fft.irfft(spectrum)
    lags = np.r_[0:SEARCH_LAG, -SEARCH_LAG:0]
    return int(lags[np.argmax(correlation[lags])])


def best_correlation(mine, reference):
    """Корреляция после выравнивания на долю отсчёта."""
    n = min(len(mine), len(reference))
    a, b = mine[:n].astype(float), reference[:n].astype(float)
    spectrum = np.fft.rfft(a, 2 * n)
    freqs = np.fft.rfftfreq(2 * n)
    norm_b = np.dot(b, b)
    best = -1.0
    for fraction in FRACTIONS:
        shifted = np.fft.irfft(spectrum * np.exp(-2j * np.pi * freqs * fraction))[:n]
        best = max(best, np.dot(shifted, b) / np.sqrt(np.dot(shifted, shifted) * norm_b + 1e-12))
    return best


@unittest.skipUnless(importlib.util.find_spec("av"), "PyAV - только в macOS")
class HelperMatchesPyavTest(unittest.TestCase):
    def test_same_sound(self):
        for path in sorted(AUDIO.iterdir()):
            if path.suffix in (".md", ".sh", ".py", ".txt") or path.stem.startswith(SKIP):
                continue
            for index, track in enumerate(audiofile.probe(path)["tracks"]):
                with self.subTest(f"{path.name}#{index}"):
                    mine, reference = audiofile.decode(path, index), pyav_decode(path, index)
                    self.assertAlmostEqual(len(mine) / RATE, len(reference) / RATE, delta=MAX_LENGTH_DIFF_S)
                    self.assertLessEqual(abs(lag_of(mine, reference)) / RATE, MAX_LAG_S)
                    limit = MIN_CORRELATION_OPUS if track["codec"] == "opus" else MIN_CORRELATION
                    self.assertGreaterEqual(best_correlation(mine, reference), limit)


if __name__ == "__main__":
    unittest.main()
