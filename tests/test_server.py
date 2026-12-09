"""Фоновый процесс озвучки на подменных синтезе и воспроизведении: python -m unittest discover -s tests"""
import json
import socket
import threading
import time
import unittest

from bormotograf.server import LocalOnly, Server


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

        def synthesize(text, engine, voice, speed):
            self.synthesized.append(text)
            return text, 1

        def play(samples, rate, speaker, host, text=None, stop=None):
            time.sleep(play_s)
            self.played.append(samples)
            return bool(stop and stop.is_set())

        def recognize(msg):
            time.sleep(asr_s)
            if msg["cmd"] == "transcribe" and msg["path"].startswith("/long"):
                raise LocalOnly
            return msg.get("pcm") or [[0.0, None, msg["path"]]]

        self.server = Server(synthesize, play, lambda path, s, r: self.written.append((path, s)), idle_min,
                             recognize, lambda kind, msg: self.warmed.append(kind))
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
        self.start(play_s=0.3)
        first = call(self.server, {"cmd": "say", "text": "первая"}, wait=False)
        time.sleep(0.1)  # первая уже играет
        second = call(self.server, {"cmd": "say", "text": "вторая"}, wait=False)
        time.sleep(0.05)
        second.close()  # say прервали, пока ждал очереди
        self.assertEqual(json.loads(first.makefile().readline()), {"ok": True})
        first.close()
        time.sleep(0.2)
        self.assertEqual(self.played, ["первая"])

    def test_interrupted_answer_drops_queued(self):
        """Пользователь перебил агента: ответ обрывается, пришедшие до этого не играются."""
        self.start(play_s=0.3)
        conns = [call(self.server, {"cmd": "say", "text": f"фраза {i}"}, wait=False) for i in range(3)]
        time.sleep(0.15)  # первая играет
        self.server.stop_playing.set()
        answers = [json.loads(c.makefile().readline()) for c in conns]
        for c in conns:
            c.close()
        self.assertEqual(answers, [{"ok": True, "interrupted": True}] * 3)
        self.assertEqual(self.played, ["фраза 0"])
        self.assertEqual(call(self.server, {"cmd": "say", "text": "новый ответ"}), {"ok": True})  # после - играет

    def test_recognition_has_own_queue(self):
        self.start(play_s=0.5, asr_s=0.0)
        speaking = call(self.server, {"cmd": "say", "text": "длинный ответ"}, wait=False)
        time.sleep(0.05)
        started = time.time()
        self.assertEqual(call(self.server, {"cmd": "recognize", "pcm": "фраза"}), {"ok": True, "value": "фраза"})
        self.assertLess(time.time() - started, 0.3)  # не ждёт, пока доиграет ответ
        self.assertEqual(call(self.server, {"cmd": "transcribe", "path": "/short.wav"}),
                         {"ok": True, "value": [[0.0, None, "/short.wav"]]})
        self.assertEqual(call(self.server, {"cmd": "transcribe", "path": "/long.wav"}), {"ok": False, "local": True})
        self.assertEqual(call(self.server, {"cmd": "warm"}), {"ok": True})
        speaking.makefile().readline()
        speaking.close()
        time.sleep(0.1)
        self.assertIn("tts", self.warmed)
        self.assertIn("asr", self.warmed)

    def test_stop_and_idle_exit(self):
        self.start()
        self.assertEqual(call(self.server, {"cmd": "stop"}), {"ok": True})
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())
        self.start(idle_min=0.02)  # 1,2 с
        self.thread.join(10)
        self.assertFalse(self.thread.is_alive())


if __name__ == "__main__":
    unittest.main()


class FollowTest(unittest.TestCase):
    """follow(): переподключение без потерь и повторов, когда источников два."""

    def test_sources_interleaved_and_reconnect(self):
        from unittest import mock

        from bormotograf import server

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
            names, events = server.follow(sources=["mic", "out"])
            got = []
            for event in events:
                if "error" in event:
                    break
                got.append((event["who"], event["text"]))
                if len(got) == 4:
                    break
        self.assertEqual(got, [("out", "a"), ("out", "b"), ("mic", "я"), ("mic", "ещё")])
        self.assertEqual(calls[1], 11.0)  # с самой ранней из последних фраз источников
