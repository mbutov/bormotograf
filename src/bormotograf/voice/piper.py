"""Голос Piper: синтез в помощнике (`bormotograf synth`, native/bormotograf/src/voice, #233).

Помощник загружает голос один раз и отвечает на запросы, пока открыт его stdin.
Модель считает библиотека sherpa-onnx: помощник открывает её файл из пакета
sherpa-onnx-core, в сам помощник она не входит.
"""

import importlib.util
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import numpy as np

from ..core import models
from ..system import native

LIBRARIES = {"win32": "sherpa-onnx-c-api.dll", "darwin": "libsherpa-onnx-c-api.dylib"}
LINUX_LIBRARY = "libsherpa-onnx-c-api.so"
CLOSE_S = 5


def library():
    """Файл библиотеки sherpa-onnx из пакета sherpa-onnx-core."""
    name = LIBRARIES.get(sys.platform, LINUX_LIBRARY)
    spec = importlib.util.find_spec("sherpa_onnx")
    for folder in spec.submodule_search_locations if spec else ():
        path = Path(folder) / "lib" / name
        if path.is_file():
            return path
    raise SystemExit(f"нет библиотеки {name} (пакет sherpa-onnx-core): переустановите bormotograf")


def command(voice, threads):
    """Команда помощника с файлами голоса voice и настройками, с которыми он обучен (Piper 1.5 - свои)."""
    helper = native.path()
    if helper is None:
        raise SystemExit(native.NO_HELPER)
    files = models.voice(voice)
    inference = files.inference
    return [str(helper), "synth", "--library", str(library()), "--model", str(files.model),
            "--tokens", str(files.tokens), "--espeak", str(files.data_dir),
            "--noise", str(inference.get("noise_scale", 0.667)), "--noise-w", str(inference.get("noise_w", 0.8)),
            "--length", str(inference.get("length_scale", 1.0)), "--threads", str(threads)]


class Piper:
    """Голос: текст, как его написали, - в звук float32 с частотой rate.

    Помощник упал на фразе - ошибка с причиной, следующая фраза запустит его заново.
    """

    def __init__(self, cmd):
        self.cmd = cmd
        self.proc = self.errors = None
        self.lock = threading.Lock()  # один запрос - один ответ
        with self.lock:
            self._start()

    def __call__(self, text, speed=1.0):
        """Скорость - в запросе: одна модель на голос при любых --speed."""
        data = text.encode("utf-8", "ignore")  # суррогаты (битый ввод терминала) не читаются
        with self.lock:
            if self.proc is None:
                self._start()
            try:
                self.proc.stdin.write(f"say {speed} {len(data)}\n".encode() + data)
                self.proc.stdin.flush()
            except OSError:  # помощник вышел: причина - в его stderr
                self._failed()
            kind, value = self._answer()
            if kind == "error":
                raise SystemExit(f"синтез: {value}")
            return self._samples(int(value))

    def close(self):
        """Закончить: помощник выходит, когда закрыт его stdin."""
        with self.lock:
            if self.proc is not None:
                self._stop()

    def _start(self):
        self.errors = tempfile.TemporaryFile()
        self.proc = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.errors)
        self.rate = int(self._answer()[1])

    def _answer(self):
        """Строка ответа: (вид, значение)."""
        line = self.proc.stdout.readline().decode("utf-8", "replace")
        if not line.endswith("\n"):
            self._failed()
        kind, _, value = line.rstrip("\n").partition(" ")
        return kind, value

    def _samples(self, count):
        data = self.proc.stdout.read(count * 4)
        if len(data) < count * 4:
            self._failed()
        return np.frombuffer(data, dtype="<f4").astype(np.float32)

    def _failed(self):
        errors = self.errors
        code = self._stop(keep_errors=True)
        errors.seek(0)
        reason = native.helper_error(errors.read(), code)
        errors.close()
        raise SystemExit(f"синтез: {reason}")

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
