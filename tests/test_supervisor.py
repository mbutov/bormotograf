"""Сторож: перезапуск рабочего процесса, захваты переживают его падение."""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from bormotograf import hub, journal, stt, supervisor
from tests.test_hub import bursts

# рабочий: первый запуск падает (код 1), второй - заказывает захват и выходит сам (код 0)
WORKER = r"""
import os, sys, time
from pathlib import Path
from bormotograf import supervisor
runs = Path(sys.argv[1]); n = int(runs.read_text()) + 1 if runs.exists() else 1; runs.write_text(str(n))
if n == 1:
    supervisor.call({"cmd": "capture", "kind": "mic", "spec": None, "host": None, "path": sys.argv[2]})
    sys.exit(1)
listing = supervisor.call({"cmd": "captures"})
Path(sys.argv[3]).write_text(str([c["alive"] for c in listing]))
sys.exit(0)
"""
DUMMY_CAPTURE = [sys.executable, "-c", "import sys; sys.stdin.read()"]  # живёт, пока открыт stdin


class SupervisorTest(unittest.TestCase):
    def test_restart_after_crash_keeps_capture(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "journal").mkdir()
            cmd = [sys.executable, "-c", WORKER, str(tmp / "runs"), str(tmp / "journal"), str(tmp / "seen")]
            sup = supervisor.Supervisor(cmd, tmp / "server.json", env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
                                        capture_cmd=lambda *a: DUMMY_CAPTURE)
            with mock.patch.object(supervisor, "PING_S", 0.2):
                code = sup.run()
            self.assertEqual(code, 0)  # второй рабочий вышел сам
            self.assertEqual((tmp / "runs").read_text(), "2")  # перезапущен один раз
            self.assertEqual((tmp / "seen").read_text(), "[True]")  # захват пережил падение
            self.assertEqual(sup.listing(), [])  # при выходе сторожа захваты закрыты
            self.assertFalse((tmp / "journal").exists())  # и журнал звука удалён

    def test_gives_up_on_crash_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            sup = supervisor.Supervisor([sys.executable, "-c", "raise SystemExit(2)"], Path(tmp) / "server.json")
            with mock.patch.object(supervisor, "PING_S", 0.1):
                self.assertEqual(sup.run(), 1)
            self.assertEqual(len(sup.restarts), supervisor.MAX_RESTARTS + 1)


class FakeAdopted:
    """Захват у сторожа, подхваченный после перезапуска."""

    def __init__(self, *args, adopt=False):
        self.closed = False

    def alive(self):
        return True

    def close(self):
        self.closed = True


class AdoptTest(unittest.TestCase):
    def test_backlog_recognized_and_replayed_after_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mic-adopted"
            writer = journal.Writer(path, "микрофон")
            signal = bursts([0.4, 1.9], 3.2)
            for i in range(0, len(signal) - stt.FRAME + 1, stt.FRAME):
                writer.write(signal[i:i + stt.FRAME])  # упавший рабочий не успел это прочитать
            (path / "state.json").write_text(json.dumps({"position": 0}))
            with mock.patch.object(hub, "SupervisedCapture", FakeAdopted):
                h = hub.Hub(lambda s, asr: "фраза", lambda a, b: False, start_capture=None, echo_canceller=None,
                            adopt=[{"kind": "mic", "spec": None, "host": None, "path": str(path)}])
                self.addCleanup(h.close)
                time.sleep(2)  # журнал дочитан без подписчиков: фразы запомнены
                got = []
                h.subscribe([("mic", None, None)], got.append, since=0)
                self.assertEqual([e["who"] for e in got], ["mic", "mic"])
                got.clear()
                h.subscribe([("mic", None, None)], got.append, since=10 ** 10)  # уже получены
                self.assertEqual(got, [])
            writer.close()


if __name__ == "__main__":
    unittest.main()
