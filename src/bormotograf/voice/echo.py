"""Эхо: как отличить звук из динамиков в микрофоне от речи пользователя (#217).

Said - что и когда сыграл агент: звук и текст ответа; repeats - фраза
микрофона повторяет слова ответа, это его эхо. Пользуется фоновый процесс
(hub.py); здесь - только звук и текст, без устройств и подписок.

Сам звук выхода вычитает из микрофона помощник (подавитель WebRTC AEC3): живой -
native/bormotograf/src/ear, из записи звонка - src/voice/recording.
"""

import re
import threading
import time

import numpy as np

from . import stt

SAID_KEEP_S = 120  # сыгранное агентом помнить столько


SAID_TAIL_S = 0.5  # звук агента доходит до микрофона с задержкой


REPEAT_SHARE = 0.6  # столько слов фразы микрофона из текста агента - это его голос


SIMILAR_WORD = 0.8  # искажённое эхо: слово агента с другим окончанием (difflib, "готова" - "готово" 0.83)


SIMILAR_MIN_LEN = 4  # короткие слова ("да", "нет", "так") - только точно


SAID_TEXT_MARGIN_S = 1.0  # слова ответа "около фразы": темп речи по ответу неровный, с запасом


def to_rate(samples, rate):
    """Звук say в частоту распознавания: фильтр и линейная интерполяция (образцу для AEC хватает)."""
    samples = np.asarray(samples, dtype=np.float32)
    if rate == stt.RATE:
        return samples
    if rate > stt.RATE:  # против наложения: всё выше новой половины частоты убрать
        taps = 63
        cutoff = 0.45 * stt.RATE / rate
        n = np.arange(taps) - (taps - 1) / 2
        h = 2 * cutoff * np.sinc(2 * cutoff * n) * np.hamming(taps)
        samples = np.convolve(samples, (h / h.sum()).astype(np.float32), mode="same")
    t = np.arange(int(len(samples) * stt.RATE / rate)) * rate / stt.RATE
    return np.interp(t, np.arange(len(samples)), samples).astype(np.float32)


class Said:
    """Что сыграл агент (say) и когда, по машинам: звук - образец для подавителя эха, и слова."""

    def __init__(self):
        self.lock = threading.Lock()
        self.items = {}  # машина (None - эта) -> [(начало по часам, звук 16 кГц, текст)]

    def add(self, host, start, samples, text=""):
        with self.lock:
            items = self.items.setdefault(host, [])
            items.append((start, samples, text or ""))
            self._prune(items)

    def _prune(self, items):
        old = time.time() - SAID_KEEP_S
        while items and items[0][0] + len(items[0][1]) / stt.RATE < old:
            del items[0]

    def recent(self, host):
        """Недавние ответы на машине host: [(начало, звук)]."""
        with self.lock:
            items = self.items.setdefault(host, [])
            self._prune(items)
            return [(start, samples) for start, samples, _ in items]

    def cut(self, host, t):
        """Ответ оборван в момент t: дальше его нет ни в образце, ни в тексте."""
        with self.lock:
            items = self.items.get(host, [])
            for k, (start, samples, text) in enumerate(items):
                if start <= t < start + len(samples) / stt.RATE:
                    keep = max(int((t - start) * stt.RATE), 0)
                    # текст - в той же доле, что и звук: темп (букв в секунду) остаётся прежним
                    items[k] = (start, samples[:keep], text[:len(text) * keep // max(len(samples), 1)])

    def text(self, host, start, end):
        """Что говорил агент, пока звучала фраза [start, end]: ответы, на которые она хотя бы
        наполовину пришлась (с запасом на задержку звука).

        Суфлёр: пользователь повторяет подсказку собеседнику сразу после неё. Такая фраза
        лишь краем задевает ответ и не должна считаться его эхом.

        Из ответа - только слова, звучавшие около фразы (по равномерному темпу, с запасом
        SAID_TEXT_MARGIN_S), а не весь текст: эхо состоит только из них, а короткая реплика
        пользователя поверх длинного ответа ("Нет, не так") почти вся есть где-то в ответе.
        """
        with self.lock:
            items = list(self.items.get(host, ()))
        need = (end - start) / 2
        parts = []
        for t, samples, text in items:
            length = len(samples) / stt.RATE
            if min(end, t + length + SAID_TAIL_S) - max(start, t) < need or not length:
                continue
            per_s = len(text) / length  # букв в секунду
            a = int(max(start - t - SAID_TAIL_S - SAID_TEXT_MARGIN_S, 0) * per_s)
            b = int(min(end - t + SAID_TEXT_MARGIN_S, length) * per_s)
            while a > 0 and text[a - 1].isalnum():  # слово целиком
                a -= 1
            while b < len(text) and text[b].isalnum():
                b += 1
            parts.append(text[a:b])
        return " ".join(parts)


def _same_word(word, known):
    """Слово агента и в искажённом эхе: распознаватель меняет окончания ("готова" вместо "готово").

    Короче SIMILAR_MIN_LEN букв - только точно; длиннее - похожесть не меньше SIMILAR_WORD
    (не "сделай" и "сделать": пользователь отвечает словами агента)."""
    if word in known:
        return True
    if len(word) < SIMILAR_MIN_LEN:
        return False
    from difflib import SequenceMatcher

    return any(len(other) >= SIMILAR_MIN_LEN and SequenceMatcher(None, word, other).ratio() >= SIMILAR_WORD
               for other in known)


def repeats(phrase, said):
    """Фраза почти целиком из слов агента: его голос, прошедший мимо подавителя."""
    words = [w.replace("ё", "е") for w in re.findall(r"\w+", phrase.lower())]
    known = {w.replace("ё", "е") for w in re.findall(r"\w+", said.lower())}
    if not words or not known:
        return False
    return sum(_same_word(w, known) for w in words) >= REPEAT_SHARE * len(words)
