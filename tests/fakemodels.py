"""Подменные модели: `BORMO_TEST_MODELS` - начало этой команды списком JSON (env).

Отвечают так же, как настоящие в помощнике (native/bormotograf/src/voice), и фоновому процессу, и
командам без него: распознавание фразы - "фраза ДЛИТЕЛЬНОСТЬ", файла - одна фраза "файл ИМЯ";
синтез - тишина по 0.05 с на букву, 16 кГц, а на текст "звук ПУТЬ" - отсчёты float32 этого файла;
отпечаток голоса - короткая фраза у первого человека, длинная у второго. На текст "сломайся" синтез
падает, на "ошибка" - отказывает.
"""

import json
import os
import sys
import time
from pathlib import Path

import numpy as np

ENV = "BORMO_TEST_MODELS"
RATE = 16000
S_PER_LETTER = 0.05
SOUND = "звук "
LOG = "BORMO_TEST_MODELS_LOG"  # сюда - запуски моделей: вид и название
SLOW = "BORMO_TEST_MODELS_SLOW"  # распознавание фразы и файла занимает столько секунд
BROKEN = "BORMO_TEST_MODELS_BROKEN"  # есть такой файл - модель не загружается и удаляет его
SHORT_S = 1.6  # фраза короче - голос первого человека
VOICES = np.eye(2, dtype="<f4")


def env(**more):
    """Переменные, с которыми bormo берёт эти модели."""
    return {ENV: json.dumps([sys.executable, str(Path(__file__).resolve())]), **more}


def recognized(kind, data):
    time.sleep(float(os.environ.get(SLOW) or 0))
    if kind == "phrase":
        return f"фраза {len(data) / 4 / RATE:.1f}"
    path = os.fsdecode(data.split(b"\n", 1)[1])
    phrase = {"start": 0.0, "end": 1.0, "text": f"файл {Path(path).name}", "track": None}
    return json.dumps({"phrases": [phrase]}, ensure_ascii=False)


def synthesized(text):
    if "сломайся" in text:
        print("помощник: модель сломалась", file=sys.stderr)
        sys.exit(1)
    if "ошибка" in text:
        raise ValueError("нет такого слова")
    if text.startswith(SOUND):
        return np.fromfile(text.removeprefix(SOUND), dtype="<f4")
    return np.zeros(int(S_PER_LETTER * len(text) * RATE), dtype="<f4")


def voiceprint(data):
    return VOICES[0 if len(data) / 4 / RATE < SHORT_S else 1]


def answer(kind, request, data):
    if kind == "recognize":
        text = recognized(request, data).encode()
        return b"text %d\n" % len(text) + text
    if kind == "voiceprint":
        print_ = voiceprint(data)
        return b"print %d\n" % len(print_) + print_.tobytes()
    sound = synthesized(data.decode())
    return b"audio %d\n" % len(sound) + sound.tobytes()


def main():
    kind, name = sys.argv[1:]
    sys.stderr.reconfigure(encoding="utf-8")
    if os.environ.get(LOG):
        with open(os.environ[LOG], "a", encoding="utf-8") as log:
            log.write(f"{kind} {name}\n")
    broken = Path(os.environ.get(BROKEN) or os.devnull)
    if broken.is_file():
        broken.unlink()
        sys.exit("помощник: модель не скачалась")
    source, sink = sys.stdin.buffer, sys.stdout.buffer
    sink.write(b"ready %d\n" % (2 if kind == "voiceprint" else RATE))
    sink.flush()
    while line := source.readline():
        request, *_speed, size = line.decode().split()
        data = source.read(int(size) * (4 if request == "phrase" else 1))
        try:
            sink.write(answer(kind, request, data))
        except ValueError as e:
            sink.write(f"error {e}\n".encode())
        sink.flush()


if __name__ == "__main__":
    main()
