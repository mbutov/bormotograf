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

from bormotograf.client import supervisor
from bormotograf.service import hub
from bormotograf.system import journal
from bormotograf.voice import stt
from tests.test_hub import bursts

# рабочий: первый запуск падает (код 1), второй - заказывает захват и выходит сам (код 0)
WORKER = r"""
import os, sys, time
from pathlib import Path
from bormotograf.client import supervisor
runs = Path(sys.argv[1]); n = int(runs.read_text()) + 1 if runs.exists() else 1; runs.write_text(str(n))
if n == 1:
    supervisor.call({"cmd": "capture", "kind": "mic", "spec": None, "host": None, "path": sys.argv[2]})
    sys.exit(1)
listing = supervisor.call({"cmd": "captures"})
Path(sys.argv[3]).write_text(str([c["alive"] for c in listing]))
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
DUMMY_CAPTURE = [sys.executable, "-c", "import sys; sys.stdin.read()"]  # живёт, пока открыт stdin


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


def remembered(h, count, timeout=20):
    """Ждать, пока источник подхваченного захвата запомнит count фраз (вместо паузы, #164)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        sources = list(h.sources.values())
        if sources and len(sources[0].recent) >= count:
            return
        time.sleep(0.05)
    raise AssertionError(f"не запомнено {count} фраз за {timeout} с")


class SupervisorTest(unittest.TestCase):
    def setUp(self):
        # сторож возвращает микрофоны по muted.json из каталога bormotograf: тест - в своём, не в настоящем
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        patcher = mock.patch.dict(os.environ, {"BORMO_MODELS": self.home.name})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_leaving_worker_not_killed_or_restarted(self):
        """После stop рабочий закрывает приём и доигрывает принятое: сторож ждёт, а не убивает как зависшего."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            cmd = [sys.executable, "-c", LEAVING_WORKER, str(tmp / "runs")]
            sup = supervisor.Supervisor(cmd, tmp / "server.json", env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)})
            # START_S с запасом: на медленном раннере запуск Python дольше 0.2 с, и сторож убивал рабочего
            # как зависшего до его "leaving" (#164)
            with mock.patch.object(supervisor, "PING_S", 0.1), mock.patch.object(supervisor, "START_S", 5):
                started = time.time()
                self.assertEqual(sup.run(), 0)
            self.assertGreater(time.time() - started, 1.2)  # дождался, а не убил через 3 неответа
            self.assertEqual((tmp / "runs").read_text(), "1")  # и не перезапустил

    def test_stop_through_supervisor(self):
        """bormo serve --stop, когда рабочий не отвечает: останавливает сторож и нового не поднимает."""
        with tempfile.TemporaryDirectory() as tmp:
            sup = supervisor.Supervisor([sys.executable, "-c", HUNG_WORKER], Path(tmp) / "server.json")
            result = []
            thread = threading.Thread(target=lambda: result.append(sup.run()))
            thread.start()
            address = {"BORMO_SUPERVISOR": f"{sup.port}:{sup.key}"}
            with mock.patch.dict(os.environ, address):
                supervisor.call({"cmd": "stop"})
            thread.join(15)
            self.assertEqual(result, [0])
            self.assertEqual(sup.restarts, [])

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

    def test_worker_behind_launcher_not_killed(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            cmd = [sys.executable, "-c", LAUNCHER, "-c", LAUNCHED_WORKER, str(tmp / "server.json"), str(tmp / "runs")]
            sup = supervisor.Supervisor(cmd, tmp / "server.json", env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)})
            # START_S - с запасом на запуск питона под нагрузкой (было 0.3 с), но меньше жизни рабочего
            with mock.patch.object(supervisor, "PING_S", 0.1), mock.patch.object(supervisor, "START_S", 1.5):
                self.assertEqual(sup.run(), 0)
            self.assertEqual((tmp / "runs").read_text(), "1")  # не убит как зависший и не перезапущен

    def test_gives_up_on_crash_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            sup = supervisor.Supervisor([sys.executable, "-c", "raise SystemExit(2)"], Path(tmp) / "server.json")
            with mock.patch.object(supervisor, "PING_S", 0.1):
                self.assertEqual(sup.run(), 1)
            self.assertEqual(len(sup.restarts), supervisor.MAX_RESTARTS + 1)


class StaleJournalTest(unittest.TestCase):
    def test_only_dead_journals_are_stale(self):
        """Сторож при запуске удаляет остатки прошлых запусков, но не журнал живого захвата другого экземпляра."""
        import subprocess

        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()
        with tempfile.TemporaryDirectory() as tmp:
            def make(name, pid=None, age=0):
                path = Path(tmp) / name
                path.mkdir()
                if pid is not None:
                    (path / "info.json").write_text(json.dumps({"pid": pid}))
                (path / "000000.pcm").write_bytes(b"\0" * 10)
                if age:
                    for item in [*path.iterdir(), path]:
                        os.utime(item, (time.time() - age, time.time() - age))
                return path

            self.assertTrue(supervisor.journal_alive(make("живой", os.getpid())))
            self.assertTrue(supervisor.journal_alive(make("открывается")))  # info.json ещё нет
            self.assertFalse(supervisor.journal_alive(make("процесса-нет", gone.pid)))
            self.assertFalse(supervisor.journal_alive(make("давно-не-пишут", os.getpid(), age=600)))
            self.assertFalse(supervisor.journal_alive(make("старый-без-описания", age=600)))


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
            writer = journal.Writer(path, "микрофон")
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



class MainExitTest(unittest.TestCase):
    def test_own_supervisor_json_removed_on_exit(self):
        """Сторож при выходе убирает свой supervisor.json, а не падает (#81)."""
        from bormotograf.core import models
        from bormotograf.system import mute

        class FakeSupervisor:
            port, key = 1, "k"

            def __init__(self, cmd, server_json):
                pass

            def run(self):
                return 0

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"BORMO_MODELS": tmp, "XDG_RUNTIME_DIR": tmp}), \
                mock.patch.object(supervisor, "Supervisor", FakeSupervisor), \
                mock.patch.object(mute, "restore_all", return_value=0), \
                mock.patch.object(sys, "argv", ["supervisor"]):
            (models.journals() / "mic-old").mkdir()  # журнал прошлого запуска: имя path было занято им
            self.assertEqual(supervisor.main(), 0)
            self.assertFalse((Path(tmp) / "supervisor.json").exists())

if __name__ == "__main__":
    unittest.main()
