"""Звук из файлов: декодирование в 16 кГц моно, дорожки записи `bormo record`, запись say -o.

Файлы читает и пишет нативный помощник (`bormotograf probe`, `decode`, `encode`,
native/bormotograf/src/files, #232): ffmpeg и PyAV для этого не нужны. Форматы -
ogg, opus, m4a, aac, mp3, wav, flac, mp4, mkv, webm.
"""

import json
import subprocess
from pathlib import Path

import numpy as np

from ..core.pcm import RATE
from ..system import native

# дорожки записи `bormo record`
MIC_TRACK = "микрофон"
THEM_TRACK = "собеседники"
MIX_TRACK = "вместе"

DECODE_GUESS_S = 60  # длительности в заголовке нет (webm, незакрытый mkv): начать с такого массива
READ_BYTES = 1 << 20  # кусок звука из помощника
PROBE_TIMEOUT_S = 60
# коды выхода помощника (native/bormotograf/src/files/mod.rs)
UNREADABLE = 3
NO_AUDIO = 4
HELPER_PREFIX = "помощник: "


class Unreadable(Exception):
    """Файл не читается как звук или видео, или в нём нет нужной звуковой дорожки."""


def decode(path, index):
    """Дорожка index файла: float32, 16 кГц, моно. Файл оборван - звук до обрыва.

    Звук пишется сразу в один массив по длительности из заголовка: список кусков и
    их склейка держали бы в памяти три копии записи (#216).
    """
    seconds = duration(path) or DECODE_GUESS_S  # и проверка, что файл есть
    audio = Growing(int((seconds + 1) * RATE))
    cmd = [helper(), "decode", str(path), "--track", str(index), "--rate", str(RATE)]
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as proc:
        while chunk := proc.stdout.read(READ_BYTES):
            audio.add(np.frombuffer(chunk, dtype="<f4"))
        errors = proc.stderr.read().decode("utf-8", "replace")
    check(proc.returncode, errors, path)
    return audio.samples()


class Growing:
    """Звук, который дописывается кусками, в одном массиве float32.

    Места не хватило - массив растёт в полтора раза; оказался вдвое больше звука
    (длительность в заголовке завышена) - отдаётся копия по размеру.
    """

    def __init__(self, capacity):
        self.data = np.empty(max(capacity, 1), dtype=np.float32)
        self.size = 0

    def add(self, chunk):
        """Дописать кусок звука в конец."""
        end = self.size + len(chunk)
        if end > len(self.data):
            grown = np.empty(max(end, len(self.data) * 3 // 2), dtype=np.float32)
            grown[:self.size] = self.data[:self.size]
            self.data = grown
        self.data[self.size:end] = chunk
        self.size = end

    def samples(self):
        """Весь записанный звук."""
        if self.size < len(self.data) // 2:
            return self.data[:self.size].copy()
        return self.data[:self.size]


def probe(path):
    """Заголовок файла: {"duration": секунды или None, "tracks": [{"title", "codec", "rate", "channels"}]}.

    Нет файла, нет прав, это каталог - OSError, как у open: его текст bormo знает (cli.py).
    """
    Path(path).open("rb").close()
    done = subprocess.run([helper(), "probe", str(path)], stdin=subprocess.DEVNULL, capture_output=True,
                          timeout=PROBE_TIMEOUT_S, check=False)
    check(done.returncode, done.stderr.decode("utf-8", "replace"), path)
    return json.loads(done.stdout)


def track_titles(path):
    """Названия звуковых дорожек файла по порядку ("" - без названия)."""
    return [track["title"] for track in probe(path)["tracks"]]


def load(path):
    """Звук файла: float32, 16 кГц, моно.

    Если звуковых дорожек несколько, берётся общая ("вместе"), а без неё все
    дорожки сводятся в одну.
    """
    titles = track_titles(path)
    if len(titles) <= 1:
        return decode(path, 0)
    if MIX_TRACK in titles:
        return decode(path, titles.index(MIX_TRACK))
    tracks = [decode(path, i) for i in range(len(titles))]
    mixed = np.zeros(max(len(t) for t in tracks), dtype=np.float32)
    for track in tracks:
        mixed[: len(track)] += track
    return np.clip(mixed, -1, 1)


def voices(path):
    """Звук, по которому голоса разделяют на говорящих: у записи звонка - дорожка собеседников."""
    titles = track_titles(path)
    if MIC_TRACK in titles and THEM_TRACK in titles:
        return decode(path, titles.index(THEM_TRACK))
    return load(path)


def duration(path):
    """Длительность файла в секундах по заголовку, без декодирования; 0 - в заголовке её нет."""
    return probe(path)["duration"] or 0


def encode(path, samples, rate):
    """Записать звук (float32 моно, частота rate) в файл; формат по расширению: ogg, opus, mp3, m4a, wav."""
    done = subprocess.run([helper(), "encode", str(path), "--rate", str(rate)],
                          input=np.asarray(samples, dtype="<f4").tobytes(), capture_output=True, check=False)
    if done.returncode:
        raise SystemExit(done.stderr.decode("utf-8", "replace").strip().removeprefix(HELPER_PREFIX))


def helper():
    """Путь к помощнику: без него файлы звука не читаются и не пишутся."""
    found = native.path()
    if found is None:
        raise SystemExit("файлы звука читает и пишет нативный помощник, а его нет (пакет bormotograf-native "
                         "для этой системы или BORMO_NATIVE=off): переустановите bormo")
    return str(found)


def check(code, errors, path):
    """Код выхода помощника: файл не читается или нет дорожки - Unreadable (причина без имени файла),
    иной сбой - SystemExit."""
    message = errors.strip().splitlines()[-1].removeprefix(HELPER_PREFIX) if errors.strip() else f"код {code}"
    message = message.removeprefix(f"{path}: ")
    if code in (UNREADABLE, NO_AUDIO):
        raise Unreadable(message)
    if code:
        raise SystemExit(f"помощник bormotograf: {message}")
