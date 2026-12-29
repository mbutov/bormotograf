"""Переписать список правок m4a: montage.py ИСХОДНЫЙ НОВЫЙ НАЧАЛО:ДЛИНА... (в секундах).

Так выглядит запись, смонтированная без перекодирования: звук в файле весь, а
играть надо отрезки. ffmpeg такой список сам не пишет. Годится для файла ffmpeg,
где moov - после звука: смещения внутри файла не меняются.
"""

import struct
import sys
from pathlib import Path


def box(kind, body):
    return struct.pack(">I4s", len(body) + 8, kind) + body


def children(data):
    at = 0
    while at < len(data):
        size, kind = struct.unpack(">I4s", data[at:at + 8])
        yield kind, data[at + 8:at + size]
        at += size


def child(data, *path):
    for wanted in path:
        data = next(body for kind, body in children(data) if kind == wanted)
    return data


def with_edits(moov, spans):
    movie_scale = struct.unpack(">I", child(moov, b"mvhd")[12:16])[0]
    media_scale = struct.unpack(">I", child(moov, b"trak", b"mdia", b"mdhd")[12:16])[0]
    entries = b"".join(struct.pack(">IiI", round(length * movie_scale), round(start * media_scale), 1 << 16)
                       for start, length in spans)
    edts = box(b"edts", box(b"elst", struct.pack(">II", 0, len(spans)) + entries))
    trak = b"".join(edts if kind == b"edts" else box(kind, body) for kind, body in children(child(moov, b"trak")))
    return b"".join(box(kind, trak if kind == b"trak" else body) for kind, body in children(moov))


def main(source, target, *spans):
    spans = [tuple(map(float, span.split(":"))) for span in spans]
    boxes = list(children(Path(source).read_bytes()))
    if [kind for kind, _ in boxes].index(b"moov") < [kind for kind, _ in boxes].index(b"mdat"):
        sys.exit("moov до звука: нужен файл без faststart")
    Path(target).write_bytes(b"".join(box(kind, with_edits(body, spans) if kind == b"moov" else body)
                                      for kind, body in boxes))


if __name__ == "__main__":
    main(*sys.argv[1:])
