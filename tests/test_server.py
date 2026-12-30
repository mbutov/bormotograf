"""Клиент фонового процесса: запуск, остановка, переподключение. Сам процесс - test_serve.py и test_hub.py."""
import io
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from bormotograf.client.server import Relay, _call


class OtherVersionTest(unittest.TestCase):
    """Процесс другой версии со слушающими клиентами не останавливается (#80)."""

    def setUp(self):
        from bormotograf.client import server as srv

        self.srv = srv
        srv._gave_up, srv._why = False, None
        self.addCleanup(setattr, srv, "_gave_up", False)
        self.addCleanup(setattr, srv, "_why", None)

    def connect(self, ping):
        from unittest import mock

        calls = []

        def call(info, message, timeout=None):
            calls.append(message["cmd"])
            return ping

        info = {"pid": 1, "port": 1, "key": "k", "version": "0.5.0 abc"}
        with mock.patch.object(self.srv, "read_info", return_value=info), \
                mock.patch.object(self.srv, "is_alive", return_value=True), \
                mock.patch.object(self.srv, "runtime_version", return_value="0.6.1 def"), \
                mock.patch.object(self.srv, "_call", side_effect=call), \
                mock.patch.object(self.srv, "_supervisor_alive", return_value=True), \
                mock.patch.object(self.srv, "START_TIMEOUT_S", 0.3):
            return self.srv._connect(), calls

    def test_busy_other_version_kept(self):
        info, calls = self.connect({"ok": True, "queued": 0, "listening": 1})
        self.assertIsNone(info)
        self.assertEqual(calls, ["ping"])  # не stop
        self.assertIn("другой версии bormo (0.5.0) слушает для 1", self.srv._no_server_note())

    def test_old_process_without_listening_count(self):
        _, calls = self.connect({"ok": True, "queued": 2})  # до #77: подписки - в queued
        self.assertEqual(calls, ["ping"])

    def test_idle_other_version_replaced(self):
        _, calls = self.connect({"ok": True, "queued": 0, "listening": 0})
        self.assertEqual(calls[:2], ["ping", "stop"])


class ConnectTest(unittest.TestCase):
    def test_gives_up_with_supervisor_and_does_not_wait_twice(self):
        """Сторож сдался (рабочий процесс падает снова и снова): команда не ждёт весь срок запуска
        и второй раз в том же запуске не ждёт вовсе."""
        import tempfile
        from unittest import mock

        from bormotograf.client import server

        alive = iter([False, True, True, False])  # до запуска нет, поднялся, сдался
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict("os.environ", {"BORMO_MODELS": tmp}), \
                mock.patch.object(server, "_spawn") as spawn, mock.patch.object(server, "_gave_up", False), \
                mock.patch.object(server, "_supervisor_alive", side_effect=lambda: next(alive, False)):
            started = time.time()
            self.assertIsNone(server._connect())
            self.assertLess(time.time() - started, 10)  # а не START_TIMEOUT_S
            self.assertEqual(spawn.call_count, 1)
            with mock.patch.object(server, "read_info", side_effect=AssertionError("второй раз не ждём")):
                self.assertIsNone(server._connect())


class SpawnEnvTest(unittest.TestCase):
    def test_background_model_not_from_launcher(self):
        """`chat --asr ru`, запустивший фоновый процесс, не меняет модель по умолчанию всем (#10)."""
        import tempfile
        from unittest import mock

        from bormotograf.client import server

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict("os.environ", {"BORMO_MODELS": tmp, "BORMO_ASR": "ru", "BORMO_MIC": "x"}), \
                mock.patch.object(server.subprocess, "Popen") as popen:
            server._spawn()
        env = popen.call_args.kwargs["env"]
        self.assertNotIn("BORMO_ASR", env)
        self.assertNotIn("BORMO_MIC", env)


class DetachTest(unittest.TestCase):
    """Фоновый процесс не потомок клиента, оборванный say не звучит заново (#225)."""

    @unittest.skipIf(sys.platform == "win32", "в Windows - DETACHED_PROCESS, дерева по ppid нет")
    def test_supervisor_is_not_child_of_client(self):
        from unittest import mock

        from bormotograf.client import server

        with tempfile.TemporaryDirectory() as tmp:
            seen = Path(tmp) / "ppid"
            fake = Path(tmp) / "bormotograf"  # вместо сторожа: пишет своего родителя
            fake.write_text(f"#!/bin/sh\nsleep 0.3\necho $PPID > {seen}\n")
            fake.chmod(0o755)
            # hosted - без Бормотограф.app: в macOS подмена попала бы в настоящее приложение
            with mock.patch.dict("os.environ", {"BORMO_MODELS": tmp, "BORMO_NATIVE": str(fake)}), \
                    mock.patch("bormotograf.system.native.hosted", list):
                server._spawn()
            for _ in range(50):
                if seen.exists() and seen.read_text().strip():
                    break
                time.sleep(0.1)
            self.assertNotEqual(int(seen.read_text()), os.getpid())

    def test_say_not_repeated_after_lost_connection(self):
        from unittest import mock

        from bormotograf.client import server

        lost = server.ConnectionLost("фоновый процесс закрыл соединение")
        with mock.patch.object(server, "_connect", return_value={"port": 1, "key": "k"}), \
                mock.patch.object(server, "_call", side_effect=lost):
            with self.assertRaises(SystemExit) as e:
                server.answer(cmd="say", text="длинная фраза")
            self.assertIn("оборван", str(e.exception.code))
            self.assertIsNone(server.answer(cmd="recognize", pcm=""))  # распознать можно и самому


class FollowTest(unittest.TestCase):
    """follow(): переподключение без потерь и повторов, когда источников два."""

    def test_sources_interleaved_and_reconnect(self):
        from unittest import mock

        from bormotograf.client import server

        calls = []
        first = [{"t": 10.0, "who": "out", "text": "a"}, {"t": 12.0, "who": "out", "text": "b"},
                 {"t": 11.0, "who": "mic", "text": "я"}]  # фраза микрофона распознана позже
        # новый рабочий процесс распознал фразы заново: начало - чуть другое (#270)
        again = [{"t": 11.004, "who": "mic", "text": "я"}, {"t": 12.02, "who": "out", "text": "b"},
                 {"t": 13.0, "who": "mic", "text": "ещё"}]

        def listen(**message):
            calls.append(message.get("since"))
            events = first if len(calls) == 1 else again if len(calls) == 2 else [{"error": "конец"}]
            return {"mic": "m", "out": "o"}, iter(events)

        with mock.patch.object(server, "listen", listen), mock.patch.object(server.time, "sleep"):
            _names, events = server.follow(sources=["mic", "out"])
            got = []
            for event in events:
                if "error" in event:
                    break
                got.append((event["who"], event["text"]))
                if len(got) == 4:
                    break
        self.assertEqual(got, [("out", "a"), ("out", "b"), ("mic", "я"), ("mic", "ещё")])
        self.assertEqual(calls[1], 11.0)  # с самой ранней из последних фраз источников


class TruncatedEventTest(unittest.TestCase):
    def test_cut_line_is_a_disconnect(self):
        """Строка события оборвана посреди отправки: конец потока, а не трассировка (#137)."""
        from unittest import mock

        from bormotograf.client import server

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        self.addCleanup(sock.close)

        def serve():
            conn, _ = sock.accept()
            with conn:
                conn.makefile().readline()
                conn.sendall(b'{"ok": true, "names": {}}\n{"t": 1.0, "who": "mic", "text": "a"}\n{"t": 2.0, "wh')

        threading.Thread(target=serve, daemon=True).start()
        with mock.patch.dict("os.environ", {}, clear=False), \
                mock.patch.object(server, "_connect", return_value={"port": sock.getsockname()[1], "key": "k"}):
            server.os.environ.pop("BORMO_NO_SERVER", None)
            _names, events = server.listen(sources=["mic"])
            self.assertEqual([e["text"] for e in events], ["a"])


class StopTest(unittest.TestCase):
    """serve --stop ждёт выхода процесса, а не "перестал отвечать" (#135)."""

    def stop(self, exits_on, supervisor=True):
        from unittest import mock

        from bormotograf.client import server

        state = {"alive": True, "calls": []}

        def supervisor_call(cmd):
            state["calls"].append(cmd)
            if exits_on == "supervisor":
                state["alive"] = False
            return {"ok": True} if supervisor else None

        with mock.patch.object(server, "read_info", return_value={"pid": 123, "port": 1, "key": "k"}), \
                mock.patch.object(server, "is_alive", return_value=True), \
                mock.patch.object(server, "_call", return_value={"ok": True}), \
                mock.patch.object(server.models, "pid_alive", side_effect=lambda pid: state["alive"]), \
                mock.patch.object(server, "_supervisor_call", side_effect=supervisor_call), \
                mock.patch.object(server, "_supervisor_alive", return_value=False), \
                mock.patch.object(server, "STOP_WAIT_S", 0.3), mock.patch.object(server.os, "kill") as kill, \
                mock.patch("sys.stderr", io.StringIO()) as err:
            code = server.stop()
        self.kills = kill.call_args_list  # сигнал - только подменный: номер 123 - чей-то настоящий
        return code, state["calls"], err.getvalue()

    def test_still_playing_is_stopped_by_supervisor(self):
        code, calls, said = self.stop(exits_on="supervisor")
        self.assertEqual((code, calls), (0, ["stop"]))
        self.assertIn("доигрывает", said)
        self.assertIn("остановлен", said)

    def test_without_supervisor_terminated_itself(self):
        """Сторожа нет: доигрывающий процесс останавливает сама команда - SIGTERM."""
        import signal

        code, calls, _ = self.stop(exits_on=None, supervisor=False)
        self.assertEqual(calls, ["stop"])
        self.assertEqual([c.args for c in self.kills], [(123, signal.SIGTERM)])
        self.assertEqual(code, 1)

    def test_not_exited_reported(self):
        code, _, said = self.stop(exits_on=None)
        self.assertEqual(code, 1)
        self.assertIn("не вышел", said)


class RelayTest(unittest.TestCase):
    """Клиент, пока ждёт фоновый процесс, показывает из его журнала загрузку моделей."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name) / "server.log"
        self.log.write_text("скачиваю старое - до запроса\n", encoding="utf-8")
        self.out = io.StringIO()
        self.relay = Relay(self.log, self.out)

    def append(self, text):
        with open(self.log, "a", encoding="utf-8", newline="") as log:
            log.write(text)

    def test_only_download_lines(self):
        self.append("# фоновый процесс 123, порт 5000\n"
                    "скачиваю https://example.org/vad.onnx - один раз, может занять несколько минут\n"
                    "\r  1 / 3 МБ\r  2 / 3 МБ\r  3 / 3 МБ\n"
                    "Fetching 2 files:  50%|#####     | 1/2\n"
                    "# Hugging Face недоступен: ConnectionError: нет сети\n"
                    "скачиваю org/gigaam с Hugging")  # строка ещё пишется
        self.relay.poll()
        self.assertEqual(self.out.getvalue().splitlines(), [
            "скачиваю https://example.org/vad.onnx - один раз, может занять несколько минут",
            "  3 / 3 МБ",
            "# Hugging Face недоступен: ConnectionError: нет сети"])
        self.append(" Face - один раз\n")
        self.relay.poll()
        self.assertEqual(self.out.getvalue().splitlines()[-1], "скачиваю org/gigaam с Hugging Face - один раз")

    def test_call_relays_while_waiting(self):
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)

        def serve():
            conn, _ = listener.accept()
            with conn:
                conn.recv(65536)
                self.append("скачиваю https://example.org/model.tar.bz2 - один раз\n")
                time.sleep(1.2)  # ответ - после нескольких опросов журнала
                conn.sendall(b'{"ok": true}\n')

        threading.Thread(target=serve, daemon=True).start()
        info = {"port": listener.getsockname()[1], "key": "k"}
        self.assertEqual(_call(info, {"cmd": "say"}, relay=self.relay), {"ok": True})
        self.assertEqual(self.out.getvalue(), "скачиваю https://example.org/model.tar.bz2 - один раз\n")

    def test_call_timeout_kept_with_relay(self):
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        info = {"port": listener.getsockname()[1], "key": "k"}
        started = time.monotonic()
        with self.assertRaises(TimeoutError):
            _call(info, {"cmd": "recognize"}, timeout=1, relay=self.relay)
        self.assertLess(time.monotonic() - started, 3)

    def test_trimmed_log_not_replayed(self):
        """Журнал обрезал запуск процесса другой командой: старые строки не показываются, новые - да."""
        self.log.write_text("", encoding="utf-8")
        self.relay.poll()
        self.append("скачиваю новое - один раз\n")
        self.relay.poll()
        self.assertEqual(self.out.getvalue(), "скачиваю новое - один раз\n")


if __name__ == "__main__":
    unittest.main()
