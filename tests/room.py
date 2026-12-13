"""Эхо без звуковых устройств: что слышит микрофон, когда из динамиков звучит образец.

Проверки обработки звука (подавитель эха, перебивание, нарезка) не должны
зависеть от оборудования и системы: звук комнаты моделируется здесь.

Путь эха: образец -> динамик (перегрузка, полоса частот) -> комната (прямой звук,
отражения, затухающий отзвук) -> микрофон (ослабление, расхождение часов,
собственный шум). Всё считается numpy, по сиду - одинаково при каждом запуске.
"""

from dataclasses import dataclass

import numpy as np

RATE = 16000


def convolve(x, h):
    """Свёртка через БПФ (длина - как у x)."""
    n = len(x) + len(h) - 1
    size = 1 << (n - 1).bit_length()
    y = np.fft.irfft(np.fft.rfft(x, size) * np.fft.rfft(h, size), size)[:len(x)]
    return y.astype(np.float32)


def band(low_hz, high_hz, taps=257):
    """Полоса динамика: КИХ-фильтр с плавными краями (маленький динамик не играет басы)."""
    freqs = np.fft.rfftfreq(taps * 4, 1 / RATE)
    gain = np.ones_like(freqs)
    if low_hz:
        gain *= 1 / np.sqrt(1 + (low_hz / np.maximum(freqs, 1.0)) ** 4)  # срез 12 дБ на октаву
    if high_hz:
        gain *= 1 / np.sqrt(1 + (freqs / high_hz) ** 8)
    h = np.fft.irfft(gain)
    h = np.roll(h, taps // 2)[:taps] * np.hanning(taps)
    return h / np.abs(np.fft.rfft(h, 4096)).max()  # в полосе - без усиления и ослабления


@dataclass
class Room:
    """Комната с динамиком и микрофоном.

    coupling - во сколько раз эхо тише образца (0.1 - на 20 дБ), delay_s - путь
    звука и буферы системы, rt60_s - время затухания отзвука на 60 дБ (0 - без
    отзвука), reverb_db - отзвук относительно прямого звука, low_hz/high_hz -
    полоса динамика, drive - перегрузка динамика (0 - без искажений, 3 - заметно),
    drift_ppm - расхождение часов выхода и микрофона, noise_db - шум микрофона.
    """

    coupling: float = 0.15
    delay_s: float = 0.04
    rt60_s: float = 0.0
    reverb_db: float = -6.0
    low_hz: float = 0.0
    high_hz: float = 0.0
    drive: float = 0.0
    drift_ppm: float = 0.0
    noise_db: float = -70.0
    seed: int = 0

    def impulse(self):
        """Отклик комнаты: прямой звук, несколько ранних отражений, затухающий хвост."""
        rng = np.random.default_rng(self.seed)
        direct = int(self.delay_s * RATE)
        length = direct + int(max(self.rt60_s, 0.01) * RATE) + 1
        h = np.zeros(length, dtype=np.float64)
        h[direct] = 1.0
        if self.rt60_s > 0:
            for _ in range(6):  # ранние отражения: стены и стол, 2-30 мс после прямого
                h[direct + int(rng.uniform(0.002, 0.03) * RATE)] += rng.uniform(-0.5, 0.5)
            t = np.arange(length - direct) / RATE
            tail = rng.standard_normal(len(t)) * np.exp(-6.9 * t / self.rt60_s)
            tail *= 10 ** (self.reverb_db / 20) / np.sqrt(np.sum(tail ** 2))
            h[direct:] += tail
        return h

    def speaker(self, ref):
        x = np.asarray(ref, dtype=np.float64)
        if self.drive:
            x = np.tanh(self.drive * x) / np.tanh(self.drive)
        if self.low_hz or self.high_hz:
            x = convolve(x, band(self.low_hz, self.high_hz))
        return x

    def echo(self, ref):
        """Эхо образца в микрофоне (та же длина, что у образца)."""
        y = convolve(self.speaker(ref), self.impulse()) * self.coupling
        if self.drift_ppm:  # часы микрофона идут иначе: эхо растягивается
            n = len(y)
            y = np.interp(np.arange(n) * (1 + self.drift_ppm * 1e-6), np.arange(n), y).astype(np.float32)
        return y

    def noise(self, n):
        rng = np.random.default_rng(self.seed + 1)
        return (rng.standard_normal(n) * 10 ** (self.noise_db / 20)).astype(np.float32)

    def mic(self, ref, near=None):
        """Микрофон: эхо образца, шум и, если есть, голос человека рядом (near)."""
        out = self.echo(ref) + self.noise(len(ref))
        if near is not None:
            out = out + near
        return out.astype(np.float32)


# комнаты для проверок: от наушников до ноутбука на столе с громкими динамиками
ROOMS = {
    "без отзвука": Room(),
    "комната с отзвуком": Room(rt60_s=0.4, reverb_db=-3.0, seed=1),
    "гулкая комната": Room(rt60_s=0.8, reverb_db=0.0, seed=2),
    "динамик ноутбука": Room(low_hz=350, high_hz=7000, drive=3.0, rt60_s=0.3, seed=3),
    "громкий динамик": Room(coupling=0.5, drive=2.0, rt60_s=0.3, seed=4),
    "шумно": Room(rt60_s=0.3, noise_db=-45, seed=5),
    "часы расходятся": Room(rt60_s=0.3, drift_ppm=200, seed=6),
    "большая задержка": Room(delay_s=0.2, rt60_s=0.3, seed=7),
}
