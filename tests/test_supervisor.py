"""Сторож: перезапуск рабочего процесса, захваты переживают его падение."""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from bormotograf.client import supervisor
from bormotograf.core import models
from bormotograf.service import hub
from bormotograf.system import native
from bormotograf.voice import stt
from tests import journalwriter
from tests.supervised import Supervised
from tests.test_hub import bursts

# рабочий: первый запуск падает (код 1), второй - заказывает захват и выходит сам (код 0)
WORKER = r"""
import json, os, sys, time
from pathlib import Path
from bormotograf.client import supervisor
runs = Path(sys.argv[1]); n = int(runs.read_text()) + 1 if runs.exists() else 1; runs.write_text(str(n))
if n == 1:
    capture = "import os, pathlib, sys; pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); sys.stdin.read()"
    supervisor.call({"cmd": "capture", "kind": "mic", "spec": None, "host": "ноутбук", "path": sys.argv[2],
                     "flags": ["raw"], "command": [sys.executable, "-c", capture, str(runs.with_name("capture"))]})
    while not runs.with_name("capture").exists():
        time.sleep(0.05)
    sys.exit(1)
listing = supervisor.call({"cmd": "captures"})
Path(sys.argv[3]).write_text(json.dumps(listing), encoding="utf-8")
sys.exit(0)
"""
# рабочий за запускателем (как python.exe окружения uv в Windows): pid в server.json - не тот,
# что у процесса, запущенного сторожем; отвечает на ping 2 с и выходит сам
LAUNCHED_WORKER = r"""
import json, os, socket, sys, threading, time
from pathlib import Path
from bormotograf.client import supervisor
srv = socket.create_server(("127.0.0.1", 0))
def answer():
    while True:
        conn, _ = srv.accept()
        conn.recv(4096)
        conn.sendall(b'{"ok": true}\n')
        conn.close()
threading.Thread(target=answer, daemon=True).start()
Path(sys.argv[1]).write_text(json.dumps({"pid": os.getpid(), "port": srv.getsockname()[1], "key": "k",
                                         "worker": os.environ.get(supervisor.WORKER_ID)}))
time.sleep(3)  # дольше START_S в тесте: прежняя ошибка (pid запускателя) убила бы его как зависший
runs = Path(sys.argv[2]); runs.write_text(str(int(runs.read_text()) + 1 if runs.exists() else 1))
"""
LAUNCHER = "import subprocess, sys; sys.exit(subprocess.call([sys.executable] + sys.argv[1:]))"


# рабочий говорит сторожу, что выходит сам, и ещё 1.5 с "доигрывает ответ", не отвечая на ping
LEAVING_WORKER = r"""
import sys, time
from pathlib import Path
from bormotograf.client import supervisor
runs = Path(sys.argv[1]); runs.write_text(str(int(runs.read_text()) + 1 if runs.exists() else 1))
supervisor.call({"cmd": "leaving"})
time.sleep(1.5)
"""
# рабочий завис при запуске: ни server.json, ни ответов
HUNG_WORKER = "import time; time.sleep(60)"
# завис только в первый раз
HUNG_ONCE_WORKER = r"""
import sys, time
from pathlib import Path
runs = Path(sys.argv[1]); n = int(runs.read_text()) + 1 if runs.exists() else 1; runs.write_text(str(n))
time.sleep(60 if n == 1 else 0)
"""
# следит, жив ли сторож
WATCHING_WORKER = r"""
import os, sys, time
from pathlib import Path
from bormotograf.client import supervisor
supervisor.watch_stdin()
Path(sys.argv[1]).write_text(str(os.getpid()))
time.sleep(60)
"""


def remembered(h, count, timeout=20):
    """Ждать, пока источник подхваченного захвата запомнит count фраз (вместо паузы, #164)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        sources = list(h.sources.values())
        if sources and len(sources[0].recent) >= count:
            return
        time.sleep(0.05)
    raise AssertionError(f"не запомнено {count} фраз за {timeout} с")


@unittest.skipUnless(native.path(), "нет помощника bormotograf")
class SupervisorTest(unittest.TestCase):
    """Настоящий сторож (bormotograf supervise), рабочие процессы - из строк выше."""

    def setUp(self):
        self.sup = Supervised(self)
        self.runs = self.sup.home / "runs"

    def test_leaving_worker_not_killed_or_restarted(self):
        """После stop рабочий закрывает приём и доигрывает принятое: сторож ждёт, а не убивает как зависшего."""
        started = time.time()
        # срок запуска с запасом: на медленном раннере запуск Python дольше 0.2 с, и сторож убивал рабочего
        # как зависшего до его "leaving" (#164)
        self.sup.start(LEAVING_WORKER, self.runs, start_s=5)
        self.assertEqual(self.sup.wait(), 0)
        self.assertGreater(time.time() - started, 1.2)  # дождался, а не убил через 3 неответа
        self.assertEqual(self.runs.read_text(), "1")  # и не перезапустил

    def test_stop_through_supervisor(self):
        """bormo serve --stop, когда рабочий не отвечает: останавливает сторож и нового не поднимает."""
        self.sup.start(HUNG_WORKER)
        with self.sup.address():
            supervisor.call({"cmd": "stop"})
        self.assertEqual(self.sup.wait(), 0)
        self.assertNotIn("перезапускаю", self.sup.log())

    def test_wrong_key_refused(self):
        self.sup.start(HUNG_WORKER)
        with self.sup.address(key="чужой"), self.assertRaisesRegex(OSError, "wrong key"):
            supervisor.call({"cmd": "stop"})
        with self.sup.address():
            self.assertEqual(supervisor.call({"cmd": "captures"}), [])  # работает дальше

    def test_restart_after_crash_keeps_capture(self):
        journal, seen = self.sup.journals / "mic-1", self.sup.home / "seen"
        journal.mkdir()
        self.sup.start(WORKER, self.runs, journal, seen, ping_s=0.2)
        self.assertEqual(self.sup.wait(), 0)  # второй рабочий вышел сам
        self.assertEqual(self.runs.read_text(), "2")  # перезапущен один раз
        [capture] = json.loads(seen.read_text(encoding="utf-8"))  # захват пережил падение
        self.assertEqual(capture, {"kind": "mic", "spec": None, "host": "ноутбук", "path": str(journal),
                                   "flags": ["raw"], "alive": True})
        self.assertFalse(models.pid_alive(int((self.sup.home / "capture").read_text())))  # закрыт при выходе
        self.assertFalse(journal.exists())  # и журнал звука удалён

    def test_worker_behind_launcher_not_killed(self):
        # срок запуска - с запасом на запуск питона под нагрузкой (было 0.3 с), но меньше жизни рабочего
        self.sup.start(LAUNCHER, "-c", LAUNCHED_WORKER, self.sup.home / "server.json", self.runs, start_s=1.5)
        self.assertEqual(self.sup.wait(), 0)
        self.assertEqual(self.runs.read_text(), "1")  # не убит как зависший и не перезапущен

    def test_hung_worker_restarted(self):
        self.sup.start(HUNG_ONCE_WORKER, self.runs, start_s=1.5)
        self.assertEqual(self.sup.wait(), 0)
        self.assertEqual(self.runs.read_text(), "2")
        self.assertIn("не отвечает, перезапускаю", self.sup.log())

    def test_gives_up_on_crash_loop(self):
        self.sup.start("import sys; print('запуск', file=sys.stderr); raise SystemExit(2)")
        self.assertEqual(self.sup.wait(), 1)
        self.assertEqual(self.sup.log().count("запуск\n"), 6)
        self.assertIn("падает снова и снова (код 2)", self.sup.log())

    def test_nothing_left_after_exit(self):
        """Журналы прошлых запусков удаляются при запуске, свой supervisor.json - при выходе (#81)."""
        (self.sup.journals / "mic-old").mkdir()
        (self.sup.journals / "mic-old" / "info.json").write_text('{"pid": 0}')
        self.sup.start("pass")
        self.assertEqual(self.sup.wait(), 0)
        self.assertEqual(list(self.sup.journals.iterdir()), [])
        self.assertFalse((self.sup.home / "supervisor.json").exists())

    def test_worker_leaves_without_supervisor(self):
        """Сторож снят: рабочий узнаёт об этом по закрытому stdin."""
        self.sup.start(WATCHING_WORKER, self.runs)
        deadline = time.time() + 20
        while not self.runs.exists() and time.time() < deadline:
            time.sleep(0.05)
        pid = int(self.runs.read_text())
        self.sup.proc.kill()
        self.sup.proc.wait()
        while models.pid_alive(pid) and time.time() < deadline:
            time.sleep(0.05)
        self.assertFalse(models.pid_alive(pid))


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
            writer = journalwriter.Writer(path, "микрофон")
            signal = bursts([0.4, 1.9], 3.2)
            for i in range(0, len(signal) - stt.FRAME + 1, stt.FRAME):
                writer.write(signal[i:i + stt.FRAME])  # упавший рабочий не успел это прочитать
            (path / "state.json").write_text(json.dumps({"position": 0}))
            with mock.patch.object(hub, "SupervisedCapture", FakeAdopted):
                h = hub.Hub(lambda s, asr: "фраза", lambda a, b, host=None: False, start_capture=None, echo_canceller=None,
                            adopt=[{"kind": "mic", "spec": None, "host": None, "path": str(path)}])
                self.addCleanup(h.close)
                remembered(h, 2)  # журнал дочитан без подписчиков: фразы запомнены
                got = []
                h.subscribe([("mic", None, None)], got.append, since=0)
                self.assertEqual([e["who"] for e in got], ["mic", "mic"])
                got.clear()
                h.subscribe([("mic", None, None)], got.append, since=10 ** 10)  # уже получены
                self.assertEqual(got, [])
            writer.close()

    def test_reconnecting_client_gets_answer_then_missed_phrases(self):
        """По соединению первой строкой идёт ответ на подписку, за ним предупреждение и пропущенные фразы.

        Раньше они уходили раньше ответа: клиент принимал первую фразу за отказ и после перезапуска
        рабочего процесса не мог переподключиться именно тогда, когда было что досылать."""
        from bormotograf.client import server
        from bormotograf.service import daemon

        def no_device(*args, **kwargs):
            raise AssertionError("новое устройство открываться не должно")

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mic-adopted"
            writer = journalwriter.Writer(path, "микрофон")
            signal = bursts([0.4, 1.9], 3.2)
            for i in range(0, len(signal) - stt.FRAME + 1, stt.FRAME):
                writer.write(signal[i:i + stt.FRAME])
            (path / "state.json").write_text(json.dumps({"position": 0}))
            with mock.patch.object(hub, "SupervisedCapture", FakeAdopted):
                h = hub.Hub(lambda s, asr: "фраза", lambda a, b, host=None: False, start_capture=no_device, echo_canceller=None,
                            adopt=[{"kind": "mic", "spec": None, "host": None, "path": str(path)}])
                srv = daemon.Server(lambda *a: ("", 1), lambda *a: False, lambda *a: None, hub=h)
                thread = threading.Thread(target=srv.run, daemon=True)
                thread.start()
                self.addCleanup(thread.join, 10)
                self.addCleanup(srv.stopping.set)
                remembered(h, 2)  # журнал дочитан без подписчиков: фразы запомнены
                h.source_note(next(iter(h.sources.values())), "внимание: проверка")
                with mock.patch.object(server, "_connect", return_value={"port": srv.port, "key": srv.key}):
                    stream = server.listen(sources=["mic"], since=0.0)
                self.assertIsNotNone(stream)  # None - клиент принял первую фразу за отказ
                names, events = stream
                self.assertEqual(names, {"mic": "микрофон"})
                got = []
                threading.Thread(target=lambda: got.extend(events), daemon=True).start()
                deadline = time.time() + 10
                while len(got) < 3 and time.time() < deadline:
                    time.sleep(0.05)
                self.assertEqual(got[0], {"note": "внимание: проверка"})
                self.assertEqual([e.get("text") for e in got[1:]], ["фраза", "фраза"])
                self.assertLess(got[1]["t"], got[2]["t"])
            writer.close()


if __name__ == "__main__":
    unittest.main()
