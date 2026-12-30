"""Синтез и ответ порознь, как их запускает фоновый процесс: модель голоса и `bormotograf answer`."""

import contextlib
import json
import subprocess
import threading

import numpy as np

from bormotograf.core import helper
from bormotograf.voice.engine import Engine

STOP_POLL_S = 0.05
PLAY_BUFFER_S = 0.2  # перебили: звук на этой машине смолкает не позже (буфер устройства выбрасывается)
LETTER_S = 0.1


class Voice:
    """Процесс синтеза cmd: текст - в звук float32 с частотой rate."""

    def __init__(self, cmd):
        self.engine = Engine(cmd, "синтез", LETTER_S)
        self.rate = self.engine.value

    def __call__(self, text, speed=1.0):
        data = text.encode()
        return self.engine.samples(f"say {speed} {len(data)}", data)


def play(samples, rate, *options, stop=None, on_start=None, on_note=None):
    """Сыграть; options - ключи answer. True - замолчал по событию stop, не доиграв; отказ - SystemExit."""
    sound = np.asarray(samples, dtype="<f4")
    command = [str(helper.required()), "answer", "--rate", str(rate), "--samples", str(len(sound)), *options]
    answer, done = {}, threading.Event()
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
        feeder = threading.Thread(target=_feed, args=(process.stdin, sound.tobytes(), stop, done), daemon=True)
        feeder.start()
        for line in process.stdout:
            answer = json.loads(line)
            if "start" in answer and on_start:
                on_start(answer["start"])
            if "note" in answer and on_note:
                on_note(answer["note"])
        done.set()
        feeder.join()
    if "played" in answer:
        return not answer["played"]
    raise SystemExit(answer.get("failed") or f"код {process.returncode}")


def _feed(stdin, sound, stop, done):
    """Звук - в stdin; закрыть его, когда помощник закончил (done) или пора замолчать (stop)."""
    with contextlib.suppress(OSError):  # помощник вышел раньше: почему - скажет его ответ
        stdin.write(sound)
        stdin.flush()
        while not done.wait(STOP_POLL_S) and not (stop and stop.is_set()):
            pass
    with contextlib.suppress(OSError):
        stdin.close()
