"""Модели sherpa-onnx в помощнике: синтез, распознавание, отпечатки голоса (#233, #234).

Помощник (native/bormotograf/src/voice) загружает модель один раз и отвечает на запросы, пока
открыт его stdin. Модель считает библиотека sherpa-onnx: помощник открывает её файл из пакета
sherpa-onnx-core, в сам помощник она не входит. Silero тем же обменом отвечает процесс Python (silero.py).
"""

import contextlib
import importlib.util
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import numpy as np

from ..core.helper import error as helper_error
from ..system import native

LIBRARIES = {"win32": "sherpa-onnx-c-api.dll", "darwin": "libsherpa-onnx-c-api.dylib"}
LINUX_LIBRARY = "libsherpa-onnx-c-api.so"
CLOSE_S = 5
ANSWER_S = 120.0  # столько модель может загружаться или думать над самым коротким запросом (#264)
SAMPLE_BYTES = 4


def threads():
    return int(os.environ.get("BORMO_THREADS", "4"))


def library():
    """Файл библиотеки sherpa-onnx из пакета sherpa-onnx-core."""
    name = LIBRARIES.get(sys.platform, LINUX_LIBRARY)
    spec = importlib.util.find_spec("sherpa_onnx")
    for folder in spec.submodule_search_locations if spec else ():
        path = Path(folder) / "lib" / name
        if path.is_file():
            return path
    raise SystemExit(f"нет библиотеки {name} (пакет sherpa-onnx-core): переустановите bormotograf")


def command(name, **options):
    """Команда помощника name с библиотекой и параметрами: noise_w=1 - это --noise-w 1."""
    helper = native.required()
    cmd = [str(helper), name, "--library", str(library())]
    for key, value in options.items():
        cmd += [f"--{key.replace('_', '-')}", str(value)]
    return cmd


class Engine:
    """Модель в помощнике: один запрос - один ответ.

    Помощник упал на запросе или завис - ошибка с причиной (SystemExit, "what: причина"), следующий
    запрос запустит его заново. Убит между запросами (системе не хватило памяти) - запустится сразу. Срок ответа - answer_s и ещё byte_s на байт запроса.
    value - что помощник сказал о модели: частота звука, размер отпечатка.
    """

    def __init__(self, cmd, what, byte_s, answer_s=ANSWER_S):
        self.cmd, self.what, self.byte_s, self.answer_s = cmd, what, byte_s, answer_s
        self.late = None  # срок, который помощник не выдержал, с
        self.proc = self.errors = None
        self.lock = threading.Lock()
        with self.lock:
            self._start()

    def samples(self, header, data):
        """Ответ на запрос - отсчёты float32."""
        return np.frombuffer(self._ask(header, data, SAMPLE_BYTES), dtype="<f4").astype(np.float32)

    def text(self, header, data, progress=None, failures=None):
        """Ответ на запрос - текст.

        progress - {вид: функция(значение)} строк о ходе долгой работы: срок ответа - от последней из них.
        failures - {вид: исключение} отказов, кроме error.
        """
        return self._ask(header, data, 1, progress or {}, failures or {}).decode("utf-8", "replace")

    def close(self):
        """Закончить: помощник выходит, когда закрыт его stdin."""
        with self.lock:
            if self.proc is not None:
                self._stop()

    def __enter__(self):
        return self

    def __exit__(self, *_error):
        self.close()

    def _ask(self, header, data, unit, progress=None, failures=None):
        with self.lock:
            if self.proc is not None and self.proc.poll() is not None:  # убит, пока ждал: фраза не виновата
                self._stop()
            if self.proc is None:
                self._start()
            with self._deadline(self.answer_s + len(data) * self.byte_s):
                try:
                    self.proc.stdin.write(header.encode() + b"\n")
                    self.proc.stdin.write(data)
                    self.proc.stdin.flush()
                except OSError:  # помощник вышел: причина - в его stderr
                    self._failed()
                kind, value = self._answer()
            while kind in (progress or {}):
                self._tell(progress[kind], value)
                with self._deadline(self.answer_s):
                    kind, value = self._answer()
            if kind in (failures or {}):
                raise failures[kind](value)
            if kind == "error":
                raise SystemExit(f"{self.what}: {value}")
            with self._deadline(self.answer_s):
                size = int(value) * unit
                found = self.proc.stdout.read(size)
                if len(found) < size:
                    self._failed()
                return found

    def _tell(self, heard, value):
        """Ход работы - спросившему; он бросил ждать - помощнику эту работу не доделывать."""
        try:
            heard(value)
        except BaseException:
            self.proc.kill()
            self._stop()
            raise

    def _start(self):
        self.late = None
        self.errors = tempfile.TemporaryFile()
        self.proc = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.errors)
        with self._deadline(self.answer_s):
            self.value = int(self._answer()[1])

    @contextlib.contextmanager
    def _deadline(self, seconds):
        """Помощник не ответил за seconds - завершить его: чтение ответа кончится, и фраза - ошибкой."""
        proc = self.proc

        def give_up():
            self.late = seconds
            proc.kill()

        timer = threading.Timer(seconds, give_up)
        timer.daemon = True
        timer.start()
        try:
            yield
        finally:
            timer.cancel()

    def _answer(self):
        """Строка ответа: (вид, значение)."""
        line = self.proc.stdout.readline().decode("utf-8", "replace")
        if not line.endswith("\n"):
            self._failed()
        kind, _, value = line.rstrip("\n").partition(" ")
        return kind, value

    def _failed(self):
        errors = self.errors
        code = self._stop(keep_errors=True)
        errors.seek(0)
        reason = f"модель не ответила за {self.late:.0f} с" if self.late else helper_error(errors.read(), code)
        errors.close()
        raise SystemExit(f"{self.what}: {reason}")

    def _stop(self, keep_errors=False):
        proc, self.proc = self.proc, None
        try:
            proc.stdin.close()
        except OSError:  # помощник уже вышел: труба закрыта с той стороны
            pass
        try:
            code = proc.wait(CLOSE_S)
        except subprocess.TimeoutExpired:
            proc.kill()
            code = proc.wait()
        proc.stdout.close()
        if not keep_errors:
            self.errors.close()
        return code


LETTER_S = 0.1  # срок синтеза - на байт текста: обычно буква синтезируется за миллисекунды


class Voice:
    """Голос Piper (piper.py) или Silero (silero.py): текст, как его написали, - в звук float32 с частотой rate."""

    def __init__(self, cmd):
        self.engine = Engine(cmd, "синтез", LETTER_S)
        self.rate = self.engine.value

    def __call__(self, text, speed=1.0):
        """Скорость - в запросе: одна модель на голос при любых --speed; Silero её не меняет."""
        data = text.encode("utf-8", "ignore")  # суррогаты (битый ввод терминала) не читаются
        return self.engine.samples(f"say {speed} {len(data)}", data)


PHRASE_BYTE_S = 1 / (16000 * SAMPLE_BYTES)  # срок для фразы растёт на её длительность


def phrase(audio):
    """Запрос со звуком фразы: (заголовок, данные)."""
    audio = np.asarray(audio, dtype="<f4")
    return f"phrase {len(audio)}", audio.tobytes()
