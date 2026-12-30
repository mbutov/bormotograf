"""Громкость входа в системе для тихого микрофона: `--mic-gain system` (#99).

По умолчанию тихий микрофон bormo усиливает сам (stt.Segmenter с gain). С
--mic-gain system помощник ещё и подстраивает громкость входа в системе
(`bormotograf input follow`, native/.../microphone/follow.rs): после каждой
фразы ему сообщают её уровень и пик. Прежнюю громкость он возвращает, когда
микрофон перестают слушать; упал он сам - её возвращает сторож.
"""

import contextlib
import json
import math
import subprocess
import sys
import threading

from ..core import helper

CLOSE_S = 15  # вернуть громкость по ssh - секунды; дольше не ждать: помощник вернёт её и без нас


def follow(volume, seg, samples):
    """Фраза нарезчика seg отрезана: её уровень речи и пик - регулятору volume (если он есть)."""
    if volume and seg is not None and seg.spoken:
        volume.observe(seg.spoken[-1][1], float(max(abs(samples.max()), abs(samples.min()))) if len(samples) else 0.0)


class SystemVolume:
    """Подстройка громкости входа одного микрофона; close() - вернуть прежнюю."""

    def __init__(self, mic=None, host=None, note=None):
        """note(text) - сказать клиентам, что громкость не подстроить (фразы идут дальше)."""
        self.note = note or (lambda text: print(f"# {text}", file=sys.stderr, flush=True))
        self.process = None
        command = [str(helper.required()), "input", "follow"]
        try:
            if host:
                from ..system import remote

                command += ["--ssh", host, "--helper", remote.helper(host)]
            elif mic:
                command += ["--mic", mic]
            self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        except (OSError, SystemExit) as e:
            self.note(f"--mic-gain system: громкость входа не подстроить: {e}")
            return
        self.reader = threading.Thread(target=self._read, name="mic-volume", daemon=True)
        self.reader.start()

    def _read(self):
        with self.process.stdout as answers:
            for line in answers:
                self.note(json.loads(line)["note"])

    def observe(self, level_db, peak):
        """Фраза отрезана: уровень её речи и пик."""
        if self.process and math.isfinite(level_db):
            with contextlib.suppress(OSError, ValueError):  # помощник вышел: почему - уже сказал
                self.process.stdin.write(json.dumps({"level": float(level_db), "peak": float(peak)}).encode() + b"\n")
                self.process.stdin.flush()

    def close(self):
        """Вернуть прежнюю громкость входа."""
        process, self.process = self.process, None
        if not process:
            return
        with contextlib.suppress(OSError):
            process.stdin.close()
        try:
            process.wait(CLOSE_S)
        except subprocess.TimeoutExpired:
            print("# громкость входа: система не ответила, прежнюю вернёт помощник или сторож", file=sys.stderr,
                  flush=True)
