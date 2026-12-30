"""Процесс модели, как его держит фоновый процесс (native/bormotograf/src/serve/engine.rs): запрос - ответ."""

import subprocess
import tempfile
import threading

import numpy as np

from bormotograf.core import helper

ANSWER_S = 60
SAMPLE_BYTES = 4


class Engine:
    """cmd работает от запроса к запросу; упал - ошибка SystemExit "what: причина", следующий запрос запустит заново.

    value - что процесс сказал о себе первой строкой: частота звука.
    """

    def __init__(self, cmd, what):
        self.cmd, self.what = cmd, what
        self._start()

    def samples(self, header, data):
        """Ответ на запрос - отсчёты float32."""
        if self.proc is None:
            self._start()
        timer = threading.Timer(ANSWER_S, self.proc.kill)
        timer.start()
        try:
            self.proc.stdin.write(header.encode() + b"\n" + data)
            self.proc.stdin.flush()
            kind, value = self._line()
            if kind == "error":
                raise SystemExit(f"{self.what}: {value}")
            return np.frombuffer(self.proc.stdout.read(int(value) * SAMPLE_BYTES), dtype="<f4").astype(np.float32)
        finally:
            timer.cancel()

    def close(self):
        """Процесс выходит сам, когда закрыт его stdin."""
        if self.proc is None:
            return None
        proc, self.proc = self.proc, None
        proc.stdin.close()
        code = proc.wait(ANSWER_S)
        proc.stdout.close()
        self.errors.close()
        return code

    def _start(self):
        self.errors = tempfile.TemporaryFile()
        self.proc = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.errors)
        self.value = int(self._line()[1])

    def _line(self):
        line = self.proc.stdout.readline().decode("utf-8")
        if not line:
            code = self.proc.wait(ANSWER_S)
            self.errors.seek(0)
            reason = helper.error(self.errors.read(), code)
            self.close()
            raise SystemExit(f"{self.what}: {reason}")
        kind, _, value = line.rstrip("\n").partition(" ")
        return kind, value
