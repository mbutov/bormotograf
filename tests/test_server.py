"""Фоновый процесс озвучки на подменных синтезе и воспроизведении: python -m unittest discover -s tests"""
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from bormotograf.client.server import Relay, _call
from bormotograf.service.daemon import LocalOnly, Server


def call(server, message, wait=True):
    conn = socket.create_connection(("127.0.0.1", server.port))
    conn.sendall((json.dumps({**message, "key": server.key}) + "\n").encode())
    if not wait:
        return conn
    data = b""
    while not data.endswith(b"\n"):
        chunk = conn.recv(4096)
        if not chunk:
            break
        data += chunk
    conn.close()
    return json.loads(data) if data else None


class ServerTest(unittest.TestCase):
    def start(self, idle_min=30, play_s=0.0, asr_s=0.0):
        self.played, self.synthesized, self.written, self.warmed = [], [], [], []

        # ошибки пользователя модули bormo сообщают через SystemExit: "нет голоса", "нет устройства"
        def synthesize(text, engine, voice, speed):
            if voice == "нет такого":
                raise SystemExit("нет голоса нет такого")
            self.synthesized.append(text)
            return text, 1

        self.playing = threading.Event()
        self.gate = threading.Event()  # снят - воспроизведение ждёт, пока тест не откроет
        self.gate.set()

        def play(samples, rate, speaker, host, text=None, stop=None):
            if speaker == "нет такого":
                raise SystemExit("нет устройства нет такого")
            self.playing.set()
            self.gate.wait(10)
            time.sleep(play_s)
            self.played.append(samples)
            return bool(stop and stop.is_set())

        def model(msg):
            if msg.get("asr") == "нет такой":
                raise SystemExit("нет модели распознавания нет такой")

        def recognize(msg):
            time.sleep(asr_s)
            model(msg)
            if msg["cmd"] == "transcribe" and msg["path"].startswith("/long"):
                raise LocalOnly
            return msg.get("pcm") or [[0.0, None, msg["path"]]]

        def warm(kind, msg):
            model(msg)
            self.warmed.append(kind)

        self.server = Server(synthesize, play, lambda path, s, r: self.written.append((path, s)), idle_min,
                             recognize, warm)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()

    def tearDown(self):
        if self.thread.is_alive():
            call(self.server, {"cmd": "stop"})
            self.thread.join(5)

    def test_plays_in_request_order(self):
        self.start(play_s=0.05)
        conns = [call(self.server, {"cmd": "say", "text": f"фраза {i}"}, wait=False) for i in range(4)]
        for c in conns:
            self.assertEqual(json.loads(c.makefile().readline()), {"ok": True})
            c.close()
        self.assertEqual(self.played, [f"фраза {i}" for i in range(4)])

    def test_file_output_and_wrong_key(self):
        self.start()
        self.assertEqual(call(self.server, {"cmd": "say", "text": "в файл", "out": "/tmp/x.wav"}), {"ok": True})
        self.assertEqual(self.written, [("/tmp/x.wav", "в файл")])
        self.assertEqual(self.played, [])
        conn = socket.create_connection(("127.0.0.1", self.server.port))
        conn.sendall(b'{"cmd": "stop", "key": "x"}\n')
        self.assertFalse(json.loads(conn.makefile().readline())["ok"])
        conn.close()
        self.assertTrue(self.thread.is_alive())

    def test_cancelled_request_is_not_played(self):
        """Без пауз (#124): первая играет, пока второй запрос не закрыт, третий - после второго."""
        self.start()
        self.gate.clear()
        first = call(self.server, {"cmd": "say", "text": "первая"}, wait=False)
        self.assertTrue(self.playing.wait(10))
        second = call(self.server, {"cmd": "say", "text": "вторая"}, wait=False)
        second.close()  # say прервали, пока ждал очереди
        self.gate.set()
        self.assertEqual(json.loads(first.makefile().readline()), {"ok": True})
        first.close()
        self.assertEqual(call(self.server, {"cmd": "say", "text": "третья"}), {"ok": True})  # очередь - по порядку
        self.assertEqual(self.played, ["первая", "третья"])

    def test_interrupted_answer_drops_queued(self):
        """Пользователь перебил агента: ответ обрывается, пришедшие до этого не играются."""
        self.start(play_s=0.3)
        self.gate.clear()  # первая играет, пока тест не перебьёт: без окна в 0.3 с (#164)
        conns = [call(self.server, {"cmd": "say", "text": f"фраза {i}"}, wait=False) for i in range(3)]
        self.assertTrue(self.playing.wait(10))  # первая играет
        self.server.stop_playing.set()
        self.gate.set()
        answers = [json.loads(c.makefile().readline()) for c in conns]
        for c in conns:
            c.close()
        self.assertEqual(answers, [{"ok": True, "interrupted": True}] * 3)
        self.assertEqual(self.played, ["фраза 0"])
        self.assertEqual(call(self.server, {"cmd": "say", "text": "новый ответ"}), {"ok": True})  # после - играет

    def test_interrupt_on_other_host_does_not_stop(self):
        """Перебили на другой машине: ответ, звучащий здесь, не обрывается и очередь не выбрасывается (#136)."""
        self.start(play_s=0.3)
        self.gate.clear()
        conns = [call(self.server, {"cmd": "say", "text": f"фраза {i}"}, wait=False) for i in range(2)]
        self.assertTrue(self.playing.wait(10))
        self.server.interrupt("laptop")
        self.gate.set()
        answers = [json.loads(c.makefile().readline()) for c in conns]
        for c in conns:
            c.close()
        self.assertEqual(answers, [{"ok": True}] * 2)
        self.assertEqual(self.played, ["фраза 0", "фраза 1"])

    def test_interrupt_on_this_host_stops(self):
        self.start(play_s=0.3)
        self.gate.clear()
        conn = call(self.server, {"cmd": "say", "text": "фраза"}, wait=False)
        self.assertTrue(self.playing.wait(10))
        self.server.interrupt(None)
        self.gate.set()
        self.assertEqual(json.loads(conn.makefile().readline()), {"ok": True, "interrupted": True})
        conn.close()

    def test_recognition_has_own_queue(self):
        self.start(play_s=0.5, asr_s=0.0)
        self.gate.clear()  # ответ звучит, пока распознавание не ответит: оно не ждёт его (#164)
        speaking = call(self.server, {"cmd": "say", "text": "длинный ответ"}, wait=False)
        self.assertTrue(self.playing.wait(10))
        self.assertEqual(call(self.server, {"cmd": "recognize", "pcm": "фраза"}), {"ok": True, "value": "фраза"})
        self.assertEqual(self.played, [])  # ответ ещё звучит
        self.assertEqual(call(self.server, {"cmd": "transcribe", "path": "/short.wav"}),
                         {"ok": True, "value": [[0.0, None, "/short.wav"]]})
        self.assertEqual(call(self.server, {"cmd": "transcribe", "path": "/long.wav"}), {"ok": False, "local": True})
        self.assertEqual(call(self.server, {"cmd": "warm"}), {"ok": True})
        self.gate.set()
        speaking.makefile().readline()
        speaking.close()
        deadline = time.time() + 10  # прогрев идёт в очереди распознавания: дождаться, а не пауза (#164)
        while "asr" not in self.warmed and time.time() < deadline:
            time.sleep(0.05)
        self.assertIn("tts", self.warmed)
        self.assertIn("asr", self.warmed)

    def test_user_error_answers_and_queues_survive(self):
        """Неверный голос, выход или модель - ответ с ошибкой, а очереди работают дальше.

        SystemExit в потоке очереди молча завершал поток: все следующие say (или transcribe) висели."""
        self.start()
        self.assertEqual(call(self.server, {"cmd": "say", "text": "а", "voice": "нет такого"}),
                         {"ok": False, "error": "нет голоса нет такого"})
        self.assertEqual(call(self.server, {"cmd": "say", "text": "б", "speaker": "нет такого"}),
                         {"ok": False, "error": "нет устройства нет такого"})
        self.assertEqual(call(self.server, {"cmd": "say", "text": "в"}), {"ok": True})
        self.assertEqual(self.played, ["в"])
        self.assertEqual(call(self.server, {"cmd": "warm", "asr": "нет такой"}), {"ok": True})  # прогрев не удался
        self.assertEqual(call(self.server, {"cmd": "recognize", "pcm": "x", "asr": "нет такой"}),
                         {"ok": False, "error": "нет модели распознавания нет такой"})
        self.assertEqual(call(self.server, {"cmd": "recognize", "pcm": "фраза"}), {"ok": True, "value": "фраза"})
        deadline = time.time() + 5
        while call(self.server, {"cmd": "ping"})["queued"] and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(call(self.server, {"cmd": "ping"})["queued"], 0)  # иначе процесс не вышел бы по простою

    def test_listeners_are_not_queue(self):
        """Открытый chat - "слушают 1", а не "в очереди 1" в serve --status (#77)."""
        self.start()
        self.server._touch(+1, listening=True)
        answer = call(self.server, {"cmd": "ping"})
        self.assertEqual((answer["queued"], answer["listening"]), (0, 1))
        self.server._touch(-1, listening=True)
        self.assertEqual(call(self.server, {"cmd": "ping"})["listening"], 0)

    def test_malformed_request_does_not_stop_server(self):
        """Запрос без ключа и не по форме (число, список, не JSON) закрывается, приём запросов жив."""
        self.start()
        for payload in (b"1\n", b"[]\n", b'"x"\n', b"null\n", b"{\n", b"\xff\xfe\n"):
            conn = socket.create_connection(("127.0.0.1", self.server.port))
            conn.settimeout(5)
            conn.sendall(payload)
            try:
                self.assertEqual(conn.recv(100), b"")  # закрыто без ответа
            except ConnectionError:
                pass  # Windows: сброс вместо закрытия
            conn.close()
        self.assertTrue(self.thread.is_alive())
        self.assertTrue(call(self.server, {"cmd": "ping"})["ok"])

    def test_idle_exit_despite_pings(self):
        """Сторож шлёт ping раз в 2 с: это не работа, процесс всё равно выходит по простою."""
        self.start(idle_min=0.02)  # 1,2 с
        deadline = time.time() + 8
        while self.thread.is_alive() and time.time() < deadline:
            try:
                call(self.server, {"cmd": "ping"})
            except OSError:
                break
            time.sleep(0.2)
        self.assertFalse(self.thread.is_alive())

    def test_silent_connection_does_not_hold_requests(self):
        """Соединение, которое молчит, не держит остальные запросы дольше срока на запрос."""
        from unittest import mock

        from bormotograf.service import daemon

        with mock.patch.object(daemon, "REQUEST_S", 0.3):
            self.start()
            silent = socket.create_connection(("127.0.0.1", self.server.port))
            started = time.time()
            self.assertTrue(call(self.server, {"cmd": "ping"})["ok"])
            self.assertLess(time.time() - started, 3)
            silent.close()

    def test_stop_and_idle_exit(self):
        self.start()
        self.assertEqual(call(self.server, {"cmd": "stop"}), {"ok": True})
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())
        self.start(idle_min=0.02)  # 1,2 с
        self.thread.join(10)
        self.assertFalse(self.thread.is_alive())


class SlowSubscriberTest(unittest.TestCase):
    """Клиент, который не читает (Ctrl+Z), не задерживает фразы остальным (#79)."""

    def test_stuck_client_does_not_block_others(self):
        import socket
        from unittest import mock

        from bormotograf.service import daemon

        sends = []

        class FakeHub:
            def subscribe(self, specs, send, *args):
                sends.append(send)
                return len(sends), {"mic": "микрофон"}, {}

            def unsubscribe(self, sid):
                pass

            def close(self, reason):
                pass

        server = Server(lambda *a: ([], 1), lambda *a, **k: False, lambda *a: None, 30, None, None, FakeHub())
        threading.Thread(target=server.run, daemon=True).start()
        self.addCleanup(server.stopping.set)

        def subscribe():
            conn = socket.create_connection(("127.0.0.1", server.port))
            conn.sendall((json.dumps({"cmd": "listen", "key": server.key}) + "\n").encode())
            reader = conn.makefile(encoding="utf-8")
            self.assertTrue(json.loads(reader.readline())["ok"])
            return conn, reader

        with mock.patch.object(daemon, "OUTBOX_MAX", 50):
            stuck, _ = subscribe()  # ответ на подписку прочитан, дальше не читает
            stuck.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            alive, reader = subscribe()
            self.addCleanup(stuck.close)
            self.addCleanup(alive.close)
            got = []
            listener = threading.Thread(target=lambda: got.extend(json.loads(reader.readline())["t"]
                                                                  for _ in range(200)), daemon=True)
            listener.start()
            text = "ф" * 32768  # 64 КБ: буферы сокетов стоящего клиента (до 4 МБ) заполняются
            started = time.time()
            for i in range(200):
                for send in sends:
                    send({"t": float(i), "who": "mic", "text": text})
                time.sleep(0.002)  # фразы идут не разом
            # поток рассылки не ждал стоящего клиента: ждал бы - висел бы без конца (соединение без
            # таймаута); 3 с на медленной машине CI с macOS не хватало
            self.assertLess(time.time() - started, 10)
            listener.join(5)
            self.assertEqual(got, [float(i) for i in range(200)])
            # очередь стоящего переполнилась - его подписка снята, живой остался. Буферы сокетов
            # в Windows больше, чем в Linux: досылать стоящему, пока не переполнятся
            deadline = time.time() + 20
            while call(server, {"cmd": "ping"})["listening"] != 1:
                self.assertLess(time.time(), deadline, "подписка клиента, который не читал, не снята")
                for _ in range(20):
                    sends[0]({"t": 0.0, "who": "mic", "text": text})
                time.sleep(0.05)


class BacklogTest(unittest.TestCase):
    """Пропущенные фразы подписчику пишутся без общей блокировки: поток рассылки их не ждёт."""

    def test_backlog_does_not_hold_delivery(self):
        text = "ф" * 32768  # 64 КБ: накопленное не помещается в буферы сокетов
        backlog = [{"note": "источник переподключён"}] + [{"t": float(i), "who": "mic", "text": text}
                                                          for i in reversed(range(200))]
        sends = []

        class FakeHub:
            def subscribe(self, specs, send, *args):
                for event in backlog:  # пропущенное - ещё до ответа на подписку
                    send(event)
                sends.append(send)
                return 1, {"mic": "микрофон"}, {}

            def unsubscribe(self, sid):
                pass

            def close(self, reason):
                pass

        server = Server(lambda *a: ([], 1), lambda *a, **k: False, lambda *a: None, 30, None, None, FakeHub())
        threading.Thread(target=server.run, daemon=True).start()
        self.addCleanup(server.stopping.set)
        conn = socket.socket()
        self.addCleanup(conn.close)
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)  # до соединения: после него Linux мог застрять
        conn.connect(("127.0.0.1", server.port))
        conn.sendall((json.dumps({"cmd": "listen", "key": server.key}) + "\n").encode())
        reader = conn.makefile(encoding="utf-8")
        self.assertTrue(json.loads(reader.readline())["ok"])  # ответ ушёл - накопленное пишется, клиент не читает
        fresh = [{"t": 1000.0 + i, "who": "mic", "text": "новая"} for i in range(3)]
        delivery = threading.Thread(target=lambda: [sends[0](event) for event in fresh], daemon=True)
        delivery.start()
        delivery.join(10)
        self.assertFalse(delivery.is_alive(), "поток рассылки ждал, пока клиент дочитает накопленное")
        got = [json.loads(reader.readline()) for _ in range(len(backlog) + len(fresh))]
        self.assertEqual(got[0], backlog[0])  # сначала не фразы, потом фразы по времени, потом новые
        self.assertEqual([e["t"] for e in got[1:]], [float(i) for i in range(200)] + [e["t"] for e in fresh])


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


class InterruptedPlayTest(unittest.TestCase):
    def test_interrupted_answer_cuts_reference_when_stopped(self):
        """play вернулся оборванным - фоновый процесс обрезает образец голоса агента в этот момент (#86)."""
        from unittest import mock

        hub = mock.Mock()
        server = Server(lambda *a: ([0.0], 1), lambda *a, **k: True, lambda *a: None, 30, None, None, hub)
        threading.Thread(target=server.run, daemon=True).start()
        self.addCleanup(server.stopping.set)
        before = time.time()
        self.assertEqual(call(server, {"cmd": "say", "text": "ответ", "ssh": "laptop"}),
                         {"ok": True, "interrupted": True})
        host, t = hub.stopped.call_args.args
        self.assertEqual(host, "laptop")
        self.assertGreaterEqual(t, before)


class FailedPlayTest(unittest.TestCase):
    def test_failed_answer_cuts_reference(self):
        """Воспроизведение упало - образец голоса агента обрезан в этот момент, клиенту - ошибка (#91)."""
        from unittest import mock

        def broken(*args):
            raise TypeError("blocksize must be between 15.0 and 512")

        hub = mock.Mock()
        server = Server(lambda *a: ([0.0], 1), broken, lambda *a: None, 30, None, None, hub)
        threading.Thread(target=server.run, daemon=True).start()
        self.addCleanup(server.stopping.set)
        self.assertEqual(call(server, {"cmd": "say", "text": "ответ", "ssh": "laptop"}),
                         {"ok": False, "error": "blocksize must be between 15.0 and 512"})
        self.assertEqual(hub.stopped.call_args.args, ("laptop",))


class WarmFailureTest(unittest.TestCase):
    def test_voice_not_downloaded_answers_error(self):
        """Прогрев бросил SystemExit (голос не скачался): поток синтеза жив, say получает ошибку (#93)."""

        def broken(*args):
            raise SystemExit("голос dmitri: Hugging Face недоступен")

        server = Server(broken, lambda *a, **k: False, lambda *a: None, 30, None, broken)
        threading.Thread(target=server.run, daemon=True).start()
        self.addCleanup(server.stopping.set)
        conn = call(server, {"cmd": "say", "text": "ответ"}, wait=False)
        conn.settimeout(10)  # раньше ответа не было никогда
        data = conn.makefile("rb").readline()
        conn.close()
        self.assertEqual(json.loads(data), {"ok": False, "error": "голос dmitri: Hugging Face недоступен"})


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
        from bormotograf.core import models

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict("os.environ", {"BORMO_MODELS": tmp, "BORMO_ASR": "ru", "BORMO_MIC": "x"}), \
                mock.patch.object(server.subprocess, "Popen") as popen:
            server._spawn()
        env = popen.call_args.kwargs["env"]
        self.assertNotIn("BORMO_ASR", env)
        self.assertNotIn("BORMO_MIC", env)
        self.assertIsNone(server.asr_key(models.DEFAULT_ASR))  # явная модель по умолчанию - та же подписка
        self.assertIsNone(server.asr_key(None))
        self.assertEqual(server.asr_key("ru"), "ru")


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
        again = [{"t": 11.0, "who": "mic", "text": "я"}, {"t": 12.0, "who": "out", "text": "b"},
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


class OpenWaitTest(unittest.TestCase):
    def test_client_waits_longer_than_device_open(self):
        """Клиент ждёт первую строку дольше, чем фоновый процесс открывает устройство: иначе ошибка
        "устройство не открылось" не доходит, и chat молча слушает сам (#133)."""
        from bormotograf.client import server
        from bormotograf.service import hub

        self.assertGreater(server.OPEN_WAIT_S, 3 * hub.START_TIMEOUT_S + 5)  # 10 + закрытие 5 + 20
        # вторая подписка ждёт, пока первая откроет устройство, - и успевает ответить клиенту (#134)
        self.assertGreater(hub.READY_WAIT_S, 3 * hub.START_TIMEOUT_S + 5)
        self.assertLess(hub.READY_WAIT_S, server.OPEN_WAIT_S)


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
