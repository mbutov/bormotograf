"""Подменные модели: `BORMO_TEST_MODELS` - начало этой команды списком JSON (env).

Отвечают так же, как настоящие в помощнике (native/bormotograf/src/voice), и фоновому процессу, и
командам без него: распознавание фразы - "фраза ДЛИТЕЛЬНОСТЬ", файла - фразы из FILES по началу его имени
или одна "файл ИМЯ", а с подсказками агента - ещё "подсказки НАЧАЛО-КОНЕЦ"; имя - из конца файла (signed):
в macOS фоновый процесс получает копию записи под другим именем;
синтез - тишина по 0.05 с на букву, 16 кГц, а на текст "звук ПУТЬ" - отсчёты float32 этого файла;
отпечаток голоса - фраза около двух секунд у второго человека, короче и длиннее - у первого. На текст "сломайся" синтез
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
SOUNDS = "BORMO_TEST_MODELS_SOUNDS"  # каталог, где лежит звук таких ответов
LOG = "BORMO_TEST_MODELS_LOG"  # сюда - запуски моделей: вид и название
SLOW = "BORMO_TEST_MODELS_SLOW"  # распознавание фразы и файла занимает столько секунд
WORDLESS = "BORMO_TEST_MODELS_WORDLESS"  # слов во фразах нет: шум
SAID = "BORMO_TEST_MODELS_SAID"  # каждая фраза распознаётся этим текстом
BROKEN = "BORMO_TEST_MODELS_BROKEN"  # есть такой файл - модель не загружается и удаляет его
# начало имени файла: [(начало, конец, текст, дорожка)]
FILES = {
    "звонок": [(0.0, 2.0, "алло", "out"), (2.5, 3.5, "привет", "mic"), (4.0, 7.0, "как дела", "out")],
    "встреча": [(0.0, 3.0, "начнём", None), (3.0, 5.0, "у меня всё готово, осталось только проверить", None),
                (5.0, 8.0, "хорошо", None)],
}
NAME_MARK = b"\nname:"
SHORT_S, LONG_S = 1.6, 2.9  # фраза короче первого или длиннее второго - голос первого человека
VOICES = np.eye(2, dtype="<f4")


def env(**more):
    """Переменные, с которыми bormo берёт эти модели."""
    return {ENV: json.dumps([sys.executable, str(Path(__file__).resolve())]), **more}


def signed(path, name):
    """Дописать в конец файла звука имя, по которому его узнает подменная модель."""
    with open(path, "ab") as file:
        file.write(NAME_MARK + name.encode())


def _name(path):
    _, mark, name = path.read_bytes().rpartition(NAME_MARK)
    return name.decode() if mark else path.name


class Unreadable(ValueError):
    """Файл - не звук."""


def recognized(kind, data):
    time.sleep(float(os.environ.get(SLOW) or 0))
    if kind == "phrase":
        if os.environ.get(WORDLESS):
            return ""
        return os.environ.get(SAID) or f"фраза {len(data) / 4 / RATE:.1f}"
    options, path = data.split(b"\n", 1)
    name = _name(Path(os.fsdecode(path)))
    if "не звук" in name:
        raise Unreadable("нет звуковой дорожки")
    said = "".join(f", подсказки {start:.0f}-{end:.0f}" for start, end in json.loads(options)["said"])
    found = next((phrases for start, phrases in FILES.items() if name.startswith(start)),
                 [(0.0, 1.0, f"файл {name}{said}", None)])
    phrases = [dict(zip(("start", "end", "text", "track"), phrase, strict=True)) for phrase in found]
    return json.dumps({"phrases": phrases}, ensure_ascii=False)


def synthesized(text):
    if "сломайся" in text:
        print("помощник: модель сломалась", file=sys.stderr)
        sys.exit(1)
    if "ошибка" in text:
        raise ValueError("нет такого слова")
    if text.startswith(SOUND):
        return np.fromfile(Path(os.environ[SOUNDS]) / text.removeprefix(SOUND), dtype="<f4")
    return np.zeros(int(S_PER_LETTER * len(text) * RATE), dtype="<f4")


def voiceprint(data):
    return VOICES[1 if SHORT_S <= len(data) / 4 / RATE <= LONG_S else 0]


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
        except Unreadable as e:
            sink.write(f"unreadable {e}\n".encode())
        except ValueError as e:
            sink.write(f"error {e}\n".encode())
        sink.flush()


if __name__ == "__main__":
    main()
