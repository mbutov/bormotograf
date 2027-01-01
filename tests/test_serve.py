"""Фоновый процесс: очереди озвучки и распознавания, протокол, выход (native/bormotograf/src/serve).

Процесс настоящий (daemon.py), устройства и модели подменены. Подписки на звук - test_hub.py.
"""

import base64
import socket
import sys
import time
import unittest
import wave

import numpy as np

from tests import daemon, fakemodels
from tests.daemon import Daemon, R, answer, until
from tests.signals import bursts

PLAYED = {"ok": True}
INTERRUPTED = {"ok": True, "interrupted": True}


def level(value, seconds):
    """Ответ, который узнаётся в сыгранном по уровню.

    С тихим шумом: в совсем ровном звуке искать эхо не по чему, и шум в микрофоне сходил за него.
    """
    noise = np.random.default_rng(3).uniform(-0.02, 0.02, int(seconds * R))
    return (value + noise).astype(np.float32)


@unittest.skipUnless(daemon.available(), "нет помощника bormotograf")
class SpeakingTest(unittest.TestCase):
    def say(self, serve, sound, **fields):
        connection = serve.connect({"cmd": "say", "text": serve.text_with(sound), **fields})
        self.addCleanup(connection.close)
        return connection

    def played(self, serve):
        """Уровни сыгранного по порядку."""
        found = np.round(serve.devices.played("out"), 1)
        return [round(float(value), 1) for value in found[np.flatnonzero(np.diff(found, prepend=0))]]

    def test_plays_in_request_order(self):
        serve = Daemon(self)
        saying = [self.say(serve, level(value, 0.2)) for value in (0.1, 0.2, 0.3, 0.4)]
        self.assertEqual([answer(connection) for connection in saying], [PLAYED] * 4)
        self.assertEqual(self.played(serve), [0.1, 0.2, 0.3, 0.4])

    def test_cancelled_request_is_not_played(self):
        serve = Daemon(self)
        first = self.say(serve, level(0.1, 1.5))
        until(serve.playing, 10)
        self.say(serve, level(0.2, 0.2)).close()  # say прервали, пока ждал очереди
        self.assertEqual(answer(self.say(serve, level(0.3, 0.2))), PLAYED)
        self.assertEqual(answer(first), PLAYED)
        self.assertEqual(self.played(serve), [0.1, 0.3])

    def test_interrupted_answer_drops_queued(self):
        """Пользователь перебил агента: ответ обрывается, пришедшие до этого не играются."""
        serve = Daemon(self)
        user = np.zeros(4 * R, np.float32)
        user[2 * R:] = np.random.default_rng(1).normal(0, 0.1, 2 * R)
        serve.play({"mic": user + np.random.default_rng(2).normal(0, 0.0005, 4 * R)}, 3.0, answer_at=0.0)
        heard = serve.listen("mic", interrupt=True)
        saying = [self.say(serve, level(value, 6)) for value in (0.1, 0.2, 0.3)]
        self.assertEqual([answer(connection) for connection in saying], [INTERRUPTED] * 3)
        self.assertEqual(self.played(serve), [0.1])
        self.assertLess(len(serve.devices.played("out")) / R, 5)  # оборван, а не доигран
        heard.wait(1)
        self.assertEqual(answer(self.say(serve, level(0.4, 0.2))), PLAYED)  # после - играет

    def test_answer_waits_for_user(self):
        """Пользователь уже говорит: ответ не звучит поверх. Договорил - ответ устарел (#281)."""
        for interrupt, said, played in ((True, INTERRUPTED, []), (False, PLAYED, [0.1])):
            with self.subTest(interrupt=interrupt):
                serve = Daemon(self)
                serve.play({"mic": bursts([1.0], 3.0, length_s=1.5)}, 3.0)
                heard = serve.listen("mic", interrupt=interrupt, speech=True)
                heard.wait(1)
                self.assertEqual(heard.events[0], {"speech": True})
                self.assertEqual(answer(self.say(serve, level(0.1, 0.3))), said)
                self.assertEqual(self.played(serve), played)
                self.assertEqual(answer(self.say(serve, level(0.2, 0.3))), PLAYED)  # ответ на его фразу

    def test_noise_does_not_hold_answer(self):
        """Шум приняли за речь, но слов в нём нет: ответ прозвучит."""
        serve = Daemon(self, env={fakemodels.WORDLESS: "1"})
        serve.play({"mic": bursts([1.0], 3.0, length_s=1.5)}, 3.0)
        heard = serve.listen("mic", interrupt=True, speech=True)
        heard.wait(1)
        self.assertEqual(answer(self.say(serve, level(0.1, 0.3))), PLAYED)
        self.assertEqual(heard.phrases(), [])

    def interrupted_at(self, *seconds, length_s=0.6, **env):
        """Ответ на 6 с, в котором на этих секундах слышен звук: подписчик, итог и сыгранное, с."""
        serve = Daemon(self, env=env)
        # с запасом: опоздай ответ на медленной машине, звук пришёлся бы на его первую секунду, когда не перебить
        serve.play({"mic": bursts(seconds, seconds[-1] + 7, length_s=length_s)}, 6.0)
        heard = serve.listen("mic", interrupt=True)
        said = answer(self.say(serve, level(0.1, 6)))
        return heard, said, len(serve.devices.played("out")) / R

    def test_resumed_after_noise(self):
        """Кашель оборвал ответ, слов не было: ответ продолжается почти с того же места (#291)."""
        heard, said, played = self.interrupted_at(2.5, **{fakemodels.WORDLESS: "1"})
        self.assertEqual(said, PLAYED)
        self.assertEqual(heard.phrases(), [])
        self.assertGreater(played, 6.05)  # последние слова до обрыва - ещё раз
        self.assertLess(played, 8.0)

    def test_nod_does_not_end_answer(self):
        """"Угу" посреди ответа: он продолжается, а фраза приходит с пометкой (#291)."""
        heard, said, played = self.interrupted_at(2.5, **{fakemodels.SAID: "Угу."})
        self.assertEqual(said, PLAYED)
        self.assertGreater(played, 5.9)
        (nod,) = heard.phrases()
        self.assertEqual((nod["text"], nod["aside"]), ("Угу.", True))

    def test_nods_in_pause_do_not_end_answer(self):
        """Ещё одно "угу", пока оборванный ответ молчит, - тоже поддакивание."""
        heard, said, _ = self.interrupted_at(3.7, 5.0, **{fakemodels.SAID: "Угу."})
        self.assertEqual(said, PLAYED)
        self.assertEqual({phrase.get("aside") for phrase in heard.phrases()}, {True})

    def test_short_stop_ends_answer(self):
        """"Стоп" короче, чем нужно перебиванию: ответ обрывает сама фраза."""
        heard, said, played = self.interrupted_at(2.0, length_s=0.3, **{fakemodels.SAID: "Стоп."})
        self.assertEqual(said, INTERRUPTED)
        self.assertLess(played, 5.0)
        heard.wait(1)  # фраза приходит сразу после того, как оборвала ответ
        self.assertNotIn("aside", heard.phrases()[0])

    def test_unseen_line_replaces_answer(self):
        """Пока ответ готовился, пользователь сказал ещё: ответ не звучит, новые строки - агенту (#292)."""
        serve = Daemon(self)
        serve.call("printed", line={"time": "10:00:01", "text": "Собери проект.", "until": 1.0})
        sound = level(0.1, 0.2)
        self.assertEqual(answer(self.say(serve, sound, seen="10:00:01")), PLAYED)
        later = {"time": "10:00:04", "text": "И тесты.", "until": 4.0, "aside": False}
        serve.call("printed", line=later)
        said = answer(self.say(serve, sound, seen="10:00:01"))
        self.assertEqual(said, {**INTERRUPTED, "lines": [later]})
        self.assertEqual(answer(self.say(serve, sound, seen="10:00:04")), PLAYED)
        self.assertEqual(answer(self.say(serve, sound)), PLAYED)  # без --seen - как раньше
        self.assertIn("10:00:02", answer(self.say(serve, sound, seen="10:00:02"))["note"])
        self.assertEqual(self.played(serve), [0.1])

    def test_answer_waits_for_line(self):
        """Фраза распознана, а chat её ещё держит: ответ ждёт строку, а не звучит (#292)."""
        serve = Daemon(self)
        serve.call("printed", line={"time": "10:00:01", "text": "Собери проект.", "until": 1.0})
        serve.play({"mic": bursts([0.5], 3.0)}, 3.0)
        heard = serve.listen("mic", interrupt=True)
        (phrase,) = heard.wait(1)
        saying = self.say(serve, level(0.1, 0.2), seen="10:00:01")
        time.sleep(0.5)
        self.assertIsNone(serve.playing())
        line = {"time": "10:00:04", "text": phrase["text"], "until": phrase["t"], "aside": False}
        serve.call("printed", line=line)
        self.assertEqual(answer(saying), {**INTERRUPTED, "lines": [line]})
        self.assertEqual(self.played(serve), [])

    def test_file_output(self):
        serve = Daemon(self)
        for name in ("ответ.wav", "ответ.ogg"):
            path = serve.tmp / name
            self.assertEqual(serve.call("say", text=serve.text_with(level(0.1, 0.5)), out=str(path)), PLAYED)
            self.assertGreater(path.stat().st_size, 100)
        with wave.open(str(serve.tmp / "ответ.wav")) as written:
            self.assertEqual((written.getframerate(), written.getnframes()), (R, R // 2))
        self.assertEqual(self.played(serve), [])
        refused = serve.call("say", text="а", out=str(serve.tmp / "нет" / "ответ.wav"))
        self.assertFalse(refused["ok"])

    def test_errors_answered_and_queue_survives(self):
        """Отказ модели, её падение, нет устройства - ответ с причиной, а очередь работает дальше."""
        serve = Daemon(self)
        for fields, reason in (({"text": "ошибка"}, "синтез: нет такого слова"),
                               ({"text": "сломайся"}, "синтез: модель сломалась"),
                               ({"text": "а", "speaker": "нет такого"}, "нет такого"),
                               ({}, "text")):
            with self.subTest(**fields):
                refused = serve.call("say", **fields)
                self.assertFalse(refused["ok"])
                self.assertIn(reason, refused["error"])
        self.assertEqual(serve.call("say", text="а"), PLAYED)
        until(lambda: serve.call("ping")["queued"] == 0, 5)  # иначе процесс не вышел бы по простою

    def test_voices(self):
        """Голос загружается один раз; у Silero неизвестный голос - xenia."""
        log = daemon.temporary(self) / "models.log"
        serve = Daemon(self, env={fakemodels.LOG: str(log)})
        out = {"text": "а", "out": str(serve.tmp / "а.wav")}
        for fields in ({}, {"engine": "piper", "speed": 1.5}, {"voice": "irina"}, {"engine": "silero"},
                       {"engine": "silero", "voice": "xenia"}, {"engine": "silero", "voice": "baya"}):
            self.assertEqual(serve.call("say", **out, **fields), PLAYED)
        self.assertEqual(log.read_text(encoding="utf-8").splitlines(),
                         ["synth dmitri", "synth irina", "silero xenia", "silero baya"])

    def test_voice_not_downloaded_answers_error(self):
        """Прогрев не удался (голос не скачался): процесс жив, следующий say загружает голос (#93)."""
        broken = daemon.temporary(self) / "broken"
        broken.touch()
        serve = Daemon(self, env={fakemodels.BROKEN: str(broken)})
        until(lambda: "# прогрев синтеза: синтез: модель не скачалась" in serve.said(), 10, serve.said)
        self.assertEqual(serve.call("say", text="а"), PLAYED)

    def test_mute_mic(self):
        """say --mute-mic: микрофон выключен на время ответа и включён после."""
        serve = Daemon(self)
        serve.devices.control("mic", muted=False)
        self.assertEqual(serve.call("say", text="а", mute_mic=True, mic="Гарнитура"), PLAYED)
        state = serve.devices.controls("mic")
        self.assertEqual([action for action in state["done"] if "mute" in action and action != "muted"],
                         ["mute", "unmute"])
        serve.devices.control("mic", fail=["mute"])
        told = serve.call("say", text="а", mute_mic=True, mic="Гарнитура")
        self.assertTrue(told["note"], told)


@unittest.skipUnless(daemon.available(), "нет помощника bormotograf")
class RecognitionTest(unittest.TestCase):
    def pcm(self, seconds):
        return base64.b64encode(level(0.1, seconds).tobytes()).decode()

    def test_own_queue(self):
        """Распознавание не ждёт, пока доиграет ответ."""
        serve = Daemon(self)
        with serve.connect({"cmd": "say", "text": serve.text_with(level(0.1, 4))}) as speaking:
            until(serve.playing, 10)
            self.assertEqual(serve.call("recognize", pcm=self.pcm(1.5)), {"ok": True, "value": "фраза 1.5"})
            self.assertTrue(serve.playing())
            self.assertEqual(answer(speaking), PLAYED)

    def test_files(self):
        serve = Daemon(self)
        path = serve.tmp / "запись.wav"
        serve.call("say", text="проба", out=str(path))
        self.assertEqual(serve.call("transcribe", path=str(path)),
                         {"ok": True, "value": [[0.0, None, "файл запись.wav"]]})
        long = serve.tmp / "длинная.wav"
        with wave.open(str(long), "wb") as writer:
            writer.setparams((1, 2, 8000, 0, "NONE", ""))
            writer.writeframes(bytes(2 * 8000 * 301))
        text = serve.tmp / "текст.wav"
        text.write_text("не звук", encoding="utf-8")
        for own in (long, text, serve.tmp / "нет.wav"):  # пусть делает сама команда
            self.assertEqual(serve.call("transcribe", path=str(own)), {"ok": False, "local": True})

    def test_warm_and_models(self):
        log = daemon.temporary(self) / "models.log"
        serve = Daemon(self, env={fakemodels.LOG: str(log)})
        self.assertEqual(serve.call("warm"), {"ok": True})
        until(lambda: serve.processes_of("fakemodels.py recognize"), 10)
        for asr in (None, "ru-en", "ru"):
            self.assertTrue(serve.call("recognize", pcm=self.pcm(1), asr=asr)["ok"])
        started = [line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("recognize")]
        self.assertEqual(started, ["recognize ru-en", "recognize ru"])

    def test_bad_sound(self):
        self.assertIn("pcm", Daemon(self).call("recognize", pcm="?")["error"])


@unittest.skipUnless(daemon.available(), "нет помощника bormotograf")
class ProtocolTest(unittest.TestCase):
    def test_key_and_command(self):
        serve = Daemon(self)
        with serve.connect({"cmd": "stop"}, key="чужой") as connection:
            self.assertEqual(answer(connection), {"ok": False, "error": "wrong key"})
        self.assertEqual(serve.call("спой"), {"ok": False, "error": "unknown command"})
        self.assertEqual(serve.call("ping"), {"ok": True, "queued": 0, "listening": 0, "idle_min": 30})
        if sys.platform != "win32":
            self.assertEqual((serve.home / "server.json").stat().st_mode & 0o777, 0o600)

    def test_malformed_request_does_not_stop_server(self):
        """Запрос без ключа и не по форме (число, список, не JSON) закрывается, приём запросов жив."""
        serve = Daemon(self)
        for payload in (b"1\n", b"[]\n", b'"x"\n', b"null\n", b"{\n", b"\xff\xfe\n"):
            with self.subTest(payload=payload), \
                    socket.create_connection(("127.0.0.1", serve.info["port"]), timeout=5) as connection:
                connection.sendall(payload)
                try:
                    self.assertEqual(connection.recv(100), b"")  # закрыто без ответа
                except ConnectionError:
                    pass  # Windows: сброс вместо закрытия
        self.assertTrue(serve.call("ping")["ok"])

    def test_silent_connection_does_not_hold_requests(self):
        serve = Daemon(self)
        with socket.create_connection(("127.0.0.1", serve.info["port"])):
            started = time.monotonic()
            self.assertTrue(serve.call("ping")["ok"])
            self.assertLess(time.monotonic() - started, 5)

    def test_listeners_are_not_queue(self):
        """Открытый chat - "слушают 1", а не "в очереди 1" в serve --status (#77)."""
        serve = Daemon(self)
        heard = serve.listen("mic")
        counts = lambda: tuple(serve.call("ping")[name] for name in ("queued", "listening"))
        self.assertEqual(counts(), (0, 1))
        heard.close()
        until(lambda: counts() == (0, 0), 10)

    def test_idle_exit_despite_pings(self):
        """Сторож шлёт ping раз в 2 с: это не работа, процесс всё равно выходит по простою, а пока
        кто-то слушает - нет."""
        serve = Daemon(self, idle_min=0.03)
        heard = serve.listen("mic")
        time.sleep(3.5)
        self.assertIsNone(serve.process.poll())
        heard.close()
        deadline = time.monotonic() + 15
        while serve.process.poll() is None and time.monotonic() < deadline:
            try:
                serve.call("ping")
            except OSError:
                break
            time.sleep(0.2)
        self.assertEqual(serve.process.wait(10), 0)
        self.assertFalse((serve.home / "server.json").exists())

    def test_stop_finishes_accepted(self):
        serve = Daemon(self)
        with serve.connect({"cmd": "say", "text": serve.text_with(level(0.1, 1.5))}) as speaking:
            until(serve.playing, 10)
            self.assertEqual(serve.call("stop"), {"ok": True})
            self.assertEqual(answer(speaking), PLAYED)
        self.assertEqual(serve.process.wait(10), 0)
        self.assertFalse((serve.home / "server.json").exists())

    def test_second_process_does_not_replace_first(self):
        serve = Daemon(self)
        second = daemon.subprocess.run(serve.process.args, env=serve.env, stdin=daemon.subprocess.PIPE,
                                       capture_output=True, timeout=20, check=False)
        self.assertEqual(second.returncode, 0)
        self.assertIn(f"уже запущен: {serve.process.pid}", second.stderr.decode())
        self.assertTrue(serve.call("ping")["ok"])

    def test_owner_gone(self):
        """Закрыт stdin: в терминале - обычная остановка, под сторожем - код 3, и сразу."""
        for env, code in (({}, 0), ({"BORMO_SUPERVISOR": daemon.FakeSupervisor(self).address}, 3)):
            with self.subTest(code=code):
                serve = Daemon(self, env=env)
                heard = serve.listen("mic")
                serve.process.stdin.close()
                self.assertEqual(serve.process.wait(10), code)
                self.assertTrue(heard.closed.wait(5))
                self.assertEqual([event.get("stopped") for event in heard.events], [True] if code == 0 else [])

    def test_supervisor_told_about_leaving(self):
        supervisor = daemon.FakeSupervisor(self)
        serve = Daemon(self, env={"BORMO_SUPERVISOR": supervisor.address, "BORMO_WORKER_ID": "метка"})
        self.assertEqual(serve.info["worker"], "метка")
        serve.call("stop")
        self.assertEqual(serve.process.wait(10), 0)
        self.assertEqual(supervisor.asked[-1], {"cmd": "leaving"})


if __name__ == "__main__":
    unittest.main()
