"""Эхо: как отличить звук из динамиков в микрофоне от речи пользователя (#217).

* Подавитель WebRTC AEC3 (считает помощник bormotograf): вычитает из
  микрофона звук выхода или голос агента.
* Said - что и когда сыграл агент: звук и текст ответа;
  repeats - фраза микрофона повторяет слова ответа, это его эхо.
* Запись звонка по дорожкам: echo_similarity, drop_echo, cancel_echo -
  фразы собеседника, услышанные микрофоном.

Пользуются фоновый процесс (hub.py: Said и repeats) и расшифровка записи
(transcribe.py); здесь - только звук и текст, без устройств и подписок. Живой
микрофон от эха очищает разбор звука в помощнике (native/bormotograf/src/ear).
"""

import contextlib
import re
import threading
import time

import numpy as np

from ..system import native
from . import engine, stt

AEC_FRAME = 160  # подавитель работает кадрами по 10 мс
AEC_ANSWER_S = 10.0  # считает он в сотни раз быстрее звука: молчит столько - завис
AEC_BLOCK = AEC_FRAME * 1600  # запись помощнику - кусками: копия всей записи заняла бы ещё столько же памяти


class EchoCanceller:
    """WebRTC AEC3 в помощнике (native/bormotograf/src/voice/echo.rs): вычитает звук выхода (ref) из микрофона.

    Длина звука - целое число кадров AEC_FRAME. Помощник упал или завис - SystemExit с причиной.
    """

    def __init__(self):
        helper = native.path()
        if helper is None:
            raise SystemExit(native.NO_HELPER)
        self.engine = engine.Engine([str(helper), "echo"], "подавитель эха", engine.PHRASE_BYTE_S, AEC_ANSWER_S)

    def process(self, mic, ref):
        blocks = [self._block(mic[k:k + AEC_BLOCK], ref[k:k + AEC_BLOCK]) for k in range(0, len(mic), AEC_BLOCK)]
        return np.concatenate(blocks) if blocks else np.zeros(0, dtype=np.float32)

    def _block(self, mic, ref):
        header, data = engine.phrase(np.concatenate([mic, ref]))
        return self.engine.samples(header, data)

    def close(self):
        self.engine.close()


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


ECHO_GAP_S = 1.0  # эхо приходит почти одновременно с оригиналом


ECHO_LAG_S = 0.5  # задержка эха: буфер вывода и путь от динамика до микрофона


AEC_WARM_S = 10.0  # подавитель сначала проходит столько записи вхолостую: узнаёт путь эха (#122)


QUIET_OUT_DB = -50.0  # собеседник тише - вычитать нечего


ECHO_ENVELOPE = 0.6  # огибающие так похожи - эхо, даже если текст распознан иначе


ECHO_ENVELOPE_TEXT = 0.3  # при совпадении слов: "Кирилл, привет" в ответ на "Привет" - не эхо


def _words(text):
    return set(re.findall(r"\w+", text.lower()))


def _envelope(samples, frame=320):
    """Громкость по 20 мс, логарифм."""
    n = len(samples) // frame
    return np.log(np.mean(samples[: n * frame].reshape(n, frame) ** 2, axis=1) + 1e-8)


def echo_similarity(mic, out):
    """Сходство огибающих фразы микрофона и выхода за то же время, 0..1.

    Эхо повторяет громкость выхода с задержкой до ECHO_LAG_S; от уровней
    микрофона и выхода сходство не зависит. Своя речь на фоне собеседника
    и тишина на выходе дают около нуля.
    """
    a, b = _envelope(mic), _envelope(out)
    best = 0.0
    for lag in range(int(ECHO_LAG_S * stt.RATE / 320) + 1):
        x, y = a[lag:], b[: len(b) - lag]
        n = min(len(x), len(y))
        if n < 10 or np.std(x[:n]) < 1e-3 or np.std(y[:n]) < 1e-3:
            continue
        best = max(best, float(np.corrcoef(x[:n], y[:n])[0, 1]))
    return best


def drop_echo(mine, theirs, mic=None, out=None):
    """Убрать фразы микрофона, повторяющие собеседника в то же время.

    Со звуком дорожек (mic, out) эхо - фраза, чья громкость повторяет выход,
    или со словами собеседника и хоть немного похожей громкостью. Без звука -
    только по словам.
    """
    kept = []
    for start, end, text in mine:
        words = _words(text)
        same_words = any(
            s - ECHO_GAP_S < end and start < e + ECHO_GAP_S and len(words & _words(t)) * 2 >= len(words)
            for s, e, t in theirs
        )
        if mic is not None and out is not None:
            a, b = int(start * stt.RATE), int(end * stt.RATE)
            similar = echo_similarity(mic[a:b], out[a:b])
            echo = similar > ECHO_ENVELOPE or (same_words and similar > ECHO_ENVELOPE_TEXT)
        else:
            echo = same_words
        if words and not echo:
            kept.append((start, end, text))
    return kept


def cancel_echo(mic, out):
    """Микрофон без звука собеседников из динамиков: подавитель эха WebRTC AEC3, как в live.

    Дорожки записи bormo record идут по одним часам, звук собеседников - образец
    для вычитания. Без этого речь пользователя, звучавшая поверх эха, пропадала
    вместе с ним: фраза целиком повторяет громкость выхода и отсеивается как эхо.

    Подавитель - всегда, когда собеседник звучит: есть ли эхо, по громкости не
    понять - в гулкой комнате и когда пользователь часто говорит поверх
    собеседника, огибающие эха и наушников почти одинаковы (#122). Сначала он
    проходит начало записи (AEC_WARM_S) вхолостую: пока он не узнал путь эха,
    он глушит и пользователя - в наушниках первые фразы целиком. Собеседник
    молчит - микрофон как есть.
    """
    if not len(out) or stt.level_db(out) <= QUIET_OUT_DB:
        return mic
    n = -(-len(mic) // AEC_FRAME) * AEC_FRAME  # подавитель берёт кадры по 10 мс
    padded = np.pad(mic, (0, n - len(mic)))
    ref = np.zeros(n, dtype=np.float32)
    ref[:min(len(out), n)] = out[:n]
    warm = min(n, int(AEC_WARM_S * stt.RATE) // AEC_FRAME * AEC_FRAME)
    with contextlib.closing(EchoCanceller()) as aec:
        aec.process(padded[:warm], ref[:warm])
        return aec.process(padded, ref)[:len(mic)]
