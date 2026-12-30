"""Голоса Silero: синтез в своём процессе Python (#235).

    python -m bormotograf.voice.silero --prepare
    python -m bormotograf.voice.silero --words
    python -m bormotograf.voice.silero --model ФАЙЛ --voice ИМЯ

Обмен - тот же, что у голоса Piper в помощнике (native/bormotograf/src/voice/synth.rs): `ready ЧАСТОТА`,
на запрос `say СКОРОСТЬ N` и N байт текста - `audio N` и отсчёты float32 или `error ПРИЧИНА`; stdin
закрыт - конец. torch - только здесь: ни его память, ни его сбой фоновый процесс не задевают.

Первая команда ставит пакеты и скачивает модели: `{"model": ФАЙЛ}`. Она отдельно, потому что первая
установка torch дольше срока ответа модели.
Вторая - текст из stdin, каким его получит голос (say --dry-run): ударения - только уже скачанной моделью.
"""

import argparse
import json
import os
import re
import sys
import warnings

import numpy as np

from ..core import models
from .speech import speakable
from .stress import Accentor

RATE = 48000
THREADS = int(os.environ.get("BORMO_THREADS", "4"))
CHUNK_CHARS = 600
LEAD_S = 0.15  # тишина в начале: устройство вывода просыпается и съедает первый слог
PAUSE_S = 0.25


def prepare():
    """Поставить и скачать всё, что нужно Silero; файл модели."""
    from ..system.uvtool import ensure_silero

    ensure_silero()
    path = models.silero()
    if models.stress() is None:
        print("# модели ударений нет, Silero ставит ударения сам", file=sys.stderr, flush=True)
    return path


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


def chunks(text, limit=CHUNK_CHARS):
    """Текст для Silero кусками до limit символов по предложениям: длинный кусок - долгий и памятью.

    У Piper то же делает помощник (voice/chunks.rs).
    """
    parts, current = [], ""
    for sentence in _pieces(text, limit):
        if current and len(current) + 1 + len(sentence) > limit:  # +1 - пробел между ними
            parts.append(current)
            current = ""
        current = f"{current} {sentence}".strip()
    if current:
        parts.append(current)
    return parts


def spoken(text, accentor):
    """Текст, который получит модель: словами и с ударениями."""
    return accentor(speakable(text, "silero"))


class Silero:
    """Модель на все голоса: текст, как его написали, - в звук float32."""

    def __init__(self, path, voice):
        import torch

        torch.set_num_threads(THREADS)
        self._model = torch.package.PackageImporter(str(path)).load_pickle("tts_models", "model")
        self._model.to(torch.device("cpu"))
        self._voice = voice
        self._stress = Accentor()

    def __call__(self, text):
        pause = np.zeros(int(RATE * PAUSE_S), dtype=np.float32)
        sound = [np.zeros(int(RATE * LEAD_S), dtype=np.float32)]
        for piece in chunks(spoken(text, self._stress)):
            sound += [self._model.apply_tts(text=piece, speaker=self._voice, sample_rate=RATE).numpy(), pause]
        return np.concatenate(sound)


def serve(synthesize, source, sink):
    """Отвечать на запросы, пока source не закрыт."""
    sink.write(b"ready %d\n" % RATE)
    sink.flush()
    while line := source.readline():
        _say, _speed, size = line.split()  # скорость - только у Piper
        text = source.read(int(size)).decode("utf-8")
        try:
            samples = np.asarray(synthesize(text), dtype="<f4")
            answer = b"audio %d\n" % len(samples) + samples.tobytes()
        except (Exception, SystemExit) as e:  # ошибка - одной фразы  # noqa: BLE001
            reason = " ".join(f"{type(e).__name__}: {e}".split())
            answer = f"error {reason}\n".encode()
        sink.write(answer)
        sink.flush()


def main():
    parser = argparse.ArgumentParser(prog="silero")
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--words", action="store_true")
    parser.add_argument("--model")
    parser.add_argument("--voice", choices=models.SILERO_VOICES)
    args = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):  # их читает помощник, а не консоль Windows
        stream.reconfigure(encoding="utf-8")
    warnings.simplefilter("ignore")  # иначе причиной сбоя назовётся предупреждение torch из stderr
    # ответы - в свой дескриптор: что напечатают uv, torch и ruaccent, уйдёт в stderr, а не в звук
    answers = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    if args.prepare:
        with answers:
            answers.write(json.dumps({"model": str(prepare())}).encode())
        return
    if args.words:
        with answers:
            answers.write(spoken(sys.stdin.buffer.read().decode("utf-8", "replace"), Accentor()).encode())
        return
    serve(Silero(args.model, args.voice), sys.stdin.buffer, answers)


if __name__ == "__main__":
    main()
