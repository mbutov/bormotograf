"""Разбор звука источника на фразы - в помощнике (native/bormotograf/src/ear, #235).

Помощник читает журнал захвата, вычитает эхо, режет звук на фразы и замечает, что пользователь
перебил агента. Здесь - его процесс: просьбы - в stdin, события - из stdout (формат - в
ear/mod.rs и ear/requests.rs).
"""

import json
import subprocess
import sys
import tempfile
import threading
import time

import numpy as np

from bormotograf.system import native
from tests import journalwriter
from tests.signals import FRAME
from tests.signals import RATE as R

CLOSE_S = 2


class Ear:
    """Процесс разбора одного источника; on_event(вид, значение, звук) - из своего потока."""

    def __init__(self, journal, on_event, position=0, gain=False, typing=False, silent_s=0.0):
        window = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
        self.on_event = on_event
        self.started = time.monotonic()
        self.lock = threading.Lock()  # просьба - целиком: строка и звук за ней
        self.proc = subprocess.Popen(
            [str(native.required()), "ear", "--journal", str(journal), "--position", str(position),
             "--gain", str(int(gain)), "--typing", str(int(typing)), "--silent-s", str(silent_s)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, **window)
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def state(self, out, interrupt, idle):
        """Что нужно от источника: вычитать звук журнала out, замечать перебивание, idle - фраз не нужно."""
        self._ask({"state": {"out": out and str(out), "interrupt": interrupt, "idle": idle}})

    def said(self, start, samples):
        """Агент начал играть samples (16 кГц) в момент start."""
        sound = np.asarray(samples, dtype="<f4")
        self._ask({"said": {"start": start, "count": len(sound)}}, sound.tobytes())

    def cut(self, t):
        """Ответ агента оборван в момент t."""
        self._ask({"cut": {"t": t}})

    def listen(self):
        """Всё, что нужно знать заранее, сказано: начать."""
        self._ask("listen")

    def finish(self):
        """Захват закончен: дочитать журнал, отдать фразы и выйти."""
        self._ask("finish")
        self.reader.join(CLOSE_S)
        self.close()

    def exit_code(self):
        """Код выхода; None - работает."""
        return self.proc.poll()

    def close(self):
        """Закончить сразу: помощник выходит, когда закрыт его stdin."""
        with self.lock:
            try:
                self.proc.stdin.close()
            except OSError:  # помощник уже вышел: труба закрыта с той стороны
                pass
        try:
            self.proc.wait(CLOSE_S)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()

    def _ask(self, request, data=b""):
        with self.lock:
            try:
                self.proc.stdin.write(json.dumps(request).encode() + b"\n" + data)
                self.proc.stdin.flush()
            except (OSError, ValueError):  # помощник вышел или закрыт: заметит хозяин (exit_code)
                pass

    def _read(self):
        try:
            self._read_events()
        except BaseException:  # событие не обработано: без чтения помощник замер бы, пусть хозяин запустит заново
            self.proc.kill()
            raise

    def _read_events(self):
        with self.proc.stdout as events:
            for line in events:
                (kind, value), = json.loads(line).items()
                count = value["count"] if kind == "phrase" else 0
                data = events.read(count * 4)
                if len(data) < count * 4:  # помощник упал посреди фразы
                    return
                self.on_event(kind, value, np.frombuffer(data, dtype="<f4").astype(np.float32))


def heard(signal, begin, out=None, **options):
    """События разбора готового журнала микрофона: [(вид, значение, звук)]; out - звук выхода."""
    events = []
    with tempfile.TemporaryDirectory() as tmp:
        paths = {}
        for name, sound in (("mic", signal), ("out", out)):
            if sound is None:
                continue
            paths[name] = f"{tmp}/{name}"
            writer = journalwriter.Writer(paths[name])
            for k in range(0, len(sound) - FRAME + 1, FRAME):
                writer.write(sound[k:k + FRAME], begin + (k + FRAME) / R)
            writer.close()
        ear = Ear(paths["mic"], lambda *event: events.append(event), **options)
        ear.state(paths.get("out"), False, False)
        ear.listen()
        ear.finish()
        assert ear.exit_code() == 0
    return events


def phrases(events):
    return [(value, sound) for kind, value, sound in events if kind == "phrase"]
