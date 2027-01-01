"""Фразы с микрофона и выхода из фонового процесса: подписки, отсев эха, перебивание, сбои источников.

Процесс настоящий (daemon.py), устройства и модели подменены: сигналы входов и ответы агента - из numpy,
эхо - через модель комнаты (room.py). Сам разбор звука на фразы - test_ear.py, журнал - test_journal.py.
"""

import json
import os
import signal
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from tests import daemon, fakemodels, journalwriter
from tests.daemon import Daemon, FakeSupervisor, until
from tests.room import Room
from tests.signals import FRAME, bursts, voiced
from tests.signals import RATE as R

RAW = {"raw": True}


@unittest.skipUnless(daemon.available(), "нет помощника bormotograf")
class PhrasesTest(unittest.TestCase):
    def serve(self, signals=None, **options):
        return Daemon(self, signals, **options)

    def test_mic_phrases_and_device_closed(self):
        serve = self.serve({"mic": bursts([0.5, 1.8], 3.0)})
        heard = serve.listen("mic")
        self.assertEqual(heard.answer["names"], {"mic": "Гарнитура"})
        events = heard.wait(2)
        self.assertEqual([event["who"] for event in events], ["mic", "mic"])
        # начало фразы - с запасом до вспышки
        self.assertTrue(0.1 <= events[0]["t"] - serve.start <= 0.55, events[0]["t"] - serve.start)
        self.assertTrue(1.4 <= events[1]["t"] - serve.start <= 1.85, events[1]["t"] - serve.start)
        lengths = [float(event["text"].split()[1]) for event in events]  # распознаванию - звук 16 кГц
        self.assertTrue(all(0.6 <= length <= 1.8 for length in lengths), lengths)
        heard.close()  # никто не слушает: микрофон закрыт, звука разговора нет
        until(lambda: not serve.journal() and not serve.processes("capture"), 15)

    def test_both_sources(self):
        serve = self.serve({"out": bursts([0.4], 3.0, seed=1), "mic": bursts([1.6], 3.0, seed=3)})
        heard = serve.listen("out", "mic")
        self.assertEqual(heard.answer["names"], {"mic": "Гарнитура", "out": "Динамики"})
        self.assertEqual(sorted(event["who"] for event in heard.wait(2)), ["mic", "out"])

    def test_mic_opened_before_output(self):
        # macOS: микрофон блютуз-наушников молчит, если process tap их выхода открыт раньше (#244)
        serve = self.serve()
        paths = serve.listen("out", "mic").answer["paths"]
        started = {kind: journalwriter.time_of(path, 0) for kind, path in paths.items()}
        self.assertLess(started["mic"], started["out"])

    def test_speech_events(self):
        """listen не отвечает агенту, пока пользователь говорит, хотя строки ещё нет."""
        serve = self.serve({"mic": bursts([0.5], 2.0)})
        heard = serve.listen("mic", speech=True)
        events = heard.wait(3)
        self.assertEqual([event["speech"] for event in events if "speech" in event], [True, False])

    def test_recording_alone_not_recognized(self):
        """Только запись: фразы не режутся и не распознаются; появился chat - режутся (#83)."""
        log = daemon.temporary(self) / "models.log"
        serve = self.serve({"mic": bursts([0.5, 4.0], 5.5)}, env={fakemodels.LOG: str(log)})
        recording = serve.listen("mic", **RAW)
        self.assertTrue(Path(recording.answer["paths"]["mic"]).is_dir())
        until(lambda: time.time() > serve.start + 2.5, 10)  # первая фраза прошла под запись
        self.assertNotIn("recognize", log.read_text(encoding="utf-8"))
        chat = serve.listen("mic")
        serve.finish()
        self.assertEqual(len(chat.events), 1, chat.events)
        self.assertGreater(chat.events[0]["t"], serve.start + 3)
        self.assertEqual(recording.events, [])

    def test_missed_phrases_after_reconnect(self):
        serve = self.serve({"mic": bursts([0.5, 1.8], 3.0)})
        everything = serve.listen("mic").wait(2)
        again = serve.listen("mic", since=everything[0]["t"])
        self.assertEqual(again.wait(1), everything[1:])

    def test_second_model(self):
        serve = self.serve({"mic": bursts([0.5], 2.0)})
        self.assertIn("нет модели распознавания нет такой", serve.listen("mic", asr="нет такой").answer["error"])
        heard = [serve.listen("mic", asr=asr) for asr in (None, "ru-en", "ru")]
        serve.finish()
        for listener in heard:
            self.assertEqual(len(listener.events), 1, listener.events)

    def test_saved_position_waits_for_recognition(self):
        """Позиция для следующего фонового процесса - до фразы, пока та не отдана."""
        serve = self.serve({"mic": bursts([0.5], 1.5)}, env={fakemodels.SLOW: "3"})
        heard = serve.listen("mic")
        until(lambda: time.time() > serve.start + 3, 10)  # фраза отрезана, распознавание идёт
        self.assertLessEqual(serve.position(), serve.start + 0.55)
        heard.wait(1)
        until(lambda: serve.position() > serve.start + 1, 2)

    def test_recognizer_failure_does_not_stop_phrases(self):
        """Модель упала на фразе: эта пропала, следующие распознаются."""
        broken = daemon.temporary(self) / "broken"
        serve = self.serve({"mic": bursts([0.5, 3.0], 4.5)}, env={fakemodels.BROKEN: str(broken)})
        ready = serve.call("say", text="а", out=str(serve.tmp / "а.wav"))
        self.assertEqual(ready, {"ok": True})  # голос загружен: упадёт распознавание
        broken.touch()
        heard = serve.listen("mic")
        serve.finish()
        self.assertEqual(len(heard.events), 1, heard.events)
        self.assertGreater(heard.events[0]["t"], serve.start + 2)

    def voices(self, serve):
        (serve.home / "voices").mkdir()
        text = json.dumps({"Я Сам": [fakemodels.VOICES[0].tolist()]}, ensure_ascii=False)
        (serve.home / "voices" / "reference.json").write_text(text, encoding="utf-8")

    def test_voice_filter(self):
        """chat --voice: только фразы голосом человека из справочника, и среди пропущенных тоже."""
        serve = self.serve({"mic": bursts([0.5], 5.0) + bursts([2.5], 5.0, length_s=1.5, seed=7)})
        self.voices(serve)
        self.assertIn("Кто-то", serve.listen("mic", voice="Кто-то").answer["error"])
        mine, everything = serve.listen("mic", voice="я сам"), serve.listen("mic")
        serve.finish()
        self.assertEqual(len(everything.events), 2, everything.events)
        self.assertEqual([event["t"] for event in mine.events], [everything.events[0]["t"]])

    def test_missed_phrases_for_voice(self):
        """Вернулся клиент с --voice: фразам, распознанным без него, отпечаток считается при досылке."""
        serve = self.serve({"mic": bursts([0.5], 5.0) + bursts([2.5], 5.0, length_s=1.5, seed=7)})
        self.voices(serve)
        everything = serve.listen("mic").wait(2)
        mine = serve.listen("mic", voice="Я Сам", since=0)
        self.assertEqual(mine.wait(1), everything[:1])

    def test_very_quiet_mic_raised(self):
        """Речь около -55 дБ (гарнитура на столе, #99) слышна; с флагом nogain - ниже границы -50 дБ."""
        quiet = (bursts([1.5], 4.0, level=0.0025, seed=1) * 0.5).astype(np.float32)
        serve = self.serve({"mic": quiet})
        raised, plain = serve.listen("mic"), serve.listen("mic", mic_flags=["nogain"])
        serve.finish()
        self.assertEqual((len(raised.events), len(plain.events)), (1, 0))

    def test_system_volume_follows_phrases(self):
        """--mic-gain system: громкость входа растёт после тихой фразы и возвращается потом (#99)."""
        serve = self.serve({"mic": (bursts([1.0], 3.0, level=0.0025, seed=1) * 0.5).astype(np.float32)})
        serve.devices.control("mic", volume=0.5)
        heard = serve.listen("mic", mic_flags=["sysgain"])
        self.assertEqual(len(heard.wait(1)), 1)
        volume = lambda: serve.devices.controls("mic")["volume"]
        until(lambda: volume() > 0.5, 10)
        heard.close()
        until(lambda: volume() == 0.5, 20)


@unittest.skipUnless(daemon.available(), "нет помощника bormotograf")
class EchoTest(unittest.TestCase):
    def test_echo_of_out_in_mic_dropped(self):
        for stall in (None, [1.6, 0.8]):  # захват выхода замер: микрофон ждёт образец, а не берёт тишину (#97)
            with self.subTest(stall=stall):
                out = bursts([0.5, 1.8], 3.0, seed=1)
                delay = int(0.12 * R)
                mic = np.concatenate([np.zeros(delay, np.float32), out[:-delay] * 0.4]) + bursts([], 3.0, seed=2)
                serve = Daemon(self, {"out": out, "mic": mic}, extra={"out": {"stall": stall}})
                heard = serve.listen("out", "mic")
                serve.finish("mic", "out")
                self.assertEqual([event["who"] for event in heard.events], ["out", "out"])

    def test_echo_dropped_in_adopted_backlog(self):
        """Новый фоновый процесс подхватил микрофон и выход с накопленным звуком: эхо в нём вычитается
        с первого отсчёта."""
        out = bursts([0.5, 1.8], 5.0, seed=1)
        mic = Room(coupling=0.3).mic(out, bursts([2.9], 5.0, seed=3))
        supervisor = FakeSupervisor(self)
        folder = daemon.temporary(self)
        begin = time.time() - 5
        for kind, sound in (("mic", mic), ("out", out)):
            writer = journalwriter.Writer(folder / kind, kind)
            for k in range(0, len(sound) - FRAME + 1, FRAME):
                writer.write(sound[k:k + FRAME], begin + (k + FRAME) / R)
            supervisor.captures.append({"kind": kind, "spec": None, "host": None, "flags": [], "alive": True,
                                        "path": str(folder / kind)})
        supervisor.captures.append({"kind": "mic", "path": str(folder / "dead"), "alive": False})
        serve = Daemon(self, env={"BORMO_SUPERVISOR": supervisor.address})
        heard = serve.listen("mic", "out", since=0)
        heard.wait(3)
        time.sleep(1)
        self.assertEqual(sorted(event["who"] for event in heard.events), ["mic", "out", "out"])
        self.assertIn({"cmd": "release", "path": str(folder / "dead")}, supervisor.asked)
        self.assertIn("подхватываю захваты звука: 2", serve.said())

    def test_reconnected_client_gets_missed(self):
        """Клиент вернулся после перезапуска процесса: сначала ответ на подписку, потом предупреждение и
        пропущенные фразы по времени."""
        supervisor = FakeSupervisor(self)
        path = daemon.temporary(self) / "mic"
        writer = journalwriter.Writer(path, "микрофон")
        sound, begin = bursts([0.4, 1.9], 3.2), time.time() - 3.2
        for k in range(0, len(sound) - FRAME + 1, FRAME):
            writer.write(sound[k:k + FRAME], begin + (k + FRAME) / R)
        supervisor.captures.append({"kind": "mic", "spec": None, "host": None, "flags": [], "alive": True,
                                    "path": str(path)})
        serve = Daemon(self, env={"BORMO_SUPERVISOR": supervisor.address})
        state = path / "state.json"
        until(lambda: state.exists() and json.loads(state.read_text())["position"] > 2.9 * R, 10)
        writer.note("внимание: проверка")
        until(lambda: "внимание: проверка" in serve.said(), 10)
        heard = serve.listen("mic", since=0)
        self.assertEqual(heard.answer["names"], {"mic": "микрофон"})
        note, *phrases = heard.wait(3)
        self.assertEqual(note, {"note": "внимание: проверка"})
        self.assertLess(phrases[0]["t"], phrases[1]["t"])
        self.assertEqual(serve.listen("mic", since=10 ** 10).wait(1), [note])  # эти фразы уже получены

    def agent_echo(self, user_at=None, coupling=0.15, user_level=0.15, interrupt=False, agent_s=2.4, out=False,
                   agent_on_out=True, canceller=None, user_s=0.6, said=None):
        """Агент говорит agent_s с 0.5 с; микрофон слышит его из динамиков (и пользователя user_s секунд).

        Эхо на 10 дБ тише пользователя: при равной громкости AEC3 глушит и его. out - выход той же
        машины ещё и слушается (live, record): образец подавителю - звук выхода. canceller - подавитель
        почти не сходится (Mac mini, гарнитура на столе, #92): срезает столько дБ. said - как распознана фраза.
        Возвращает (ответ на say, фразы - время от начала звука).
        """
        agent = voiced(list(np.arange(0.0, agent_s - 0.5, 0.6)), agent_s, 120, seed=4)
        begin = int(0.5 * R)
        mic = bursts([], 5.0, seed=5)
        if user_at is not None:
            user = voiced([user_at], 5.0, 210, level=user_level, seed=5)
            user[int((user_at + user_s) * R):] = 0
            mic += user
        # эхо через комнату: задержка 40 мс, отражения и отзвук (room.py)
        mic[begin:begin + len(agent)] += Room(coupling=coupling, rt60_s=0.3, reverb_db=-6.0, seed=3).echo(agent)
        signals = {"mic": mic}
        if out:
            sound = np.zeros(int(5.0 * R), np.float32)
            if agent_on_out:  # иначе say играет на другом устройстве, а слушается этот выход
                sound[begin:begin + len(agent)] = agent
            signals["out"] = sound
        env = {"BORMOTOGRAF_FAKE_CANCELLER": canceller, fakemodels.SAID: said}
        serve = Daemon(self, env={name: str(value) for name, value in env.items() if value is not None})
        serve.play(signals, 3.0, answer_at=0.5)
        if out:
            serve.listen("out", **RAW)
        heard = serve.listen("mic", interrupt=interrupt)
        saying = serve.connect({"cmd": "say", "text": serve.text_with(agent)})
        self.addCleanup(saying.close)
        serve.finish()
        return daemon.answer(saying), [event | {"t": event["t"] - serve.start} for event in heard.phrases()]

    def agent_echoes(self, *scenarios, **common):
        """agent_echo для каждого сценария: [(сценарий, ответ на say, фразы)]; несколько сразу - они в реальном
        времени."""
        with ThreadPoolExecutor(3) as pool:
            heard = pool.map(lambda options: self.agent_echo(**common, **options), scenarios)
            return [(options, *found) for options, found in zip(scenarios, heard, strict=True)]

    def test_agent_voice_dropped(self):
        # canceller 0 - динамики ноутбука по ssh (#181): без перебивания - по времени ответа
        for options, said, phrases in self.agent_echoes({}, {"coupling": 0.0066}, {"canceller": 0}):
            with self.subTest(**options):
                self.assertEqual((said, phrases), ({"ok": True}, []))

    def test_agent_alone_not_interrupted(self):
        scenarios = (
            {}, {"coupling": 0.0066}, {"out": True},
            {"out": True, "agent_on_out": False},  # say играет на другом устройстве: эхо агента - не перебивание
            {"canceller": 3},  # эхо, которое подавитель не срезал: микрофон не громче ожидаемого эха (#92)
        )
        for options, said, phrases in self.agent_echoes(*scenarios, interrupt=True, agent_s=4.0):
            with self.subTest(**options):
                self.assertEqual((said, phrases), ({"ok": True}, []))

    def test_user_interrupts_agent(self):
        scenarios = {}, {"coupling": 0.0066, "user_level": 0.021}, {"out": True}, {"canceller": 3}
        for options, said, phrases in self.agent_echoes(*scenarios, user_at=2.5, interrupt=True, agent_s=4.0):
            with self.subTest(**options):
                self.assertEqual(said, {"ok": True, "interrupted": True})
                if "canceller" not in options:  # и фраза, которой перебили, дошла
                    self.assertEqual([event["who"] for event in phrases], ["mic"])

    def test_interrupting_phrase_heard(self):
        scenarios = {}, {"coupling": 0.0066, "user_level": 0.021}
        for options, _, phrases in self.agent_echoes(*scenarios, user_at=2.0, interrupt=True):
            with self.subTest(**options):
                self.assertEqual([event["who"] for event in phrases], ["mic"])
                self.assertLess(phrases[0]["t"], 2.4)  # раньше 2.0 - начало с остатком эха (#269)

    def test_short_stop_quieter_than_echo(self):
        """Короткое слово намного тише голоса агента похоже на остаток эха: "стоп" всё равно слышно (#293)."""
        quiet = {"user_at": 2.0, "user_s": 0.25, "user_level": 0.015, "coupling": 0.05}
        scenarios = {"said": "Стоп.", **quiet}, {"said": "Ок.", **quiet}
        stopped, other = self.agent_echoes(*scenarios, interrupt=True, agent_s=4.0)
        self.assertEqual(stopped[1], {"ok": True, "interrupted": True})
        self.assertEqual(stopped[2][0]["text"], "Стоп.")
        self.assertEqual(other[1:], ({"ok": True}, []))

    def test_words_of_agent_dropped(self):
        """Подавитель пропустил эхо, но распознаны слова самого ответа (#92, лаптоп по --ssh)."""
        serve = Daemon(self)
        text = "фраза 0.9 фраза 1.0 фраза 1.1 фраза 1.2 фраза 1.3 фраза 1.4"  # 3 с тишины вместо голоса
        serve.play({"mic": bursts([1.2], 4.0)}, 3.0)
        heard = serve.listen("mic", interrupt=True)
        saying = serve.connect({"cmd": "say", "text": text})
        self.addCleanup(saying.close)
        serve.finish()
        self.assertEqual(heard.phrases(), [])


@unittest.skipUnless(daemon.available(), "нет помощника bormotograf")
class FailuresTest(unittest.TestCase):
    def kill(self, pid):
        os.kill(pid, signal.SIGTERM if os.name == "nt" else signal.SIGKILL)

    def test_broken_ear_restarted(self):
        """Разбор упал: запускается заново с того же места, фразы не теряются и не повторяются."""
        serve = Daemon(self, {"mic": bursts([0.5, 2.8], 4.5)}, options=["--ear-s", 0])
        heard = serve.listen("mic")
        heard.wait(1)
        until(lambda: serve.position() > serve.start + 0.8, 5)
        ear, = serve.processes("ear")
        self.kill(ear)
        serve.finish()
        self.assertEqual(serve.said().count("запускаю заново"), 1)
        starts = [event["t"] - serve.start for event in heard.events]
        self.assertEqual(len(starts), 2, starts)
        self.assertAlmostEqual(starts[1], 2.6, delta=0.3)

    def test_ear_broken_at_once_is_error(self):
        """Разбор падает сразу: клиентам - ошибка, а не бесконечные перезапуски."""
        serve = Daemon(self)
        heard = serve.listen("mic")
        ear, = until(lambda: serve.processes("ear"), 5)
        self.kill(ear)
        self.assertIn("разбор звука завершился", heard.wait(1)[0]["error"])
        until(lambda: not serve.journal() and not serve.processes("capture"), 15)

    def test_capture_restarted_once_when_slow_to_open(self):
        """Устройство не открылось в срок - захват заново, а не ошибка клиенту (#82). Вторая подписка
        ждёт этого и получает имя и журнал нового захвата (#134)."""
        serve = Daemon(self, extra={"mic": {"hangs": 1}}, options=["--open-s", 1])
        found = []
        first = threading.Thread(target=lambda: found.append(serve.listen("mic")))
        first.start()
        until(lambda: serve.processes("capture"), 5)
        second = serve.listen("mic", **RAW)
        first.join(20)
        self.assertIn("запускаю захват заново", serve.said())
        for listener in (*found, second):
            self.assertEqual(listener.answer["names"], {"mic": "Гарнитура"})
            self.assertTrue(Path(listener.answer["paths"]["mic"]).is_dir())
        self.assertEqual(len(serve.journal()), 1)

    def test_device_error(self):
        serve = Daemon(self, extra={"mic": {"hangs": 9}}, options=["--open-s", 0.5])
        self.assertIn("usb", serve.listen("mic", mic="usb").answer["error"])
        found = []  # устройство не открылось: ошибка - и тому, кто подписался вторым
        clients = [threading.Thread(target=lambda: found.append(serve.listen("mic").answer)) for _ in range(2)]
        for client in clients:
            client.start()
        for client in clients:
            client.join(20)
        self.assertEqual(len(found), 2)
        for refused in found:
            self.assertFalse(refused["ok"])
            self.assertIn("устройство mic не открылось", refused["error"])
            self.assertEqual("macOS спрашивает разрешение" in refused["error"], sys.platform == "darwin")  # (#276)
        until(lambda: serve.call("ping")["listening"] == 0, 5)
        self.assertEqual(serve.journal(), [])

    def test_device_failed_later(self):
        serve = Daemon(self, extra={"mic": {"fail_after": 1.5}})
        self.assertIn("устройство отказало: Гарнитура", serve.listen("mic").wait(1)[0]["error"])

    def test_silent_mic_note(self):
        """Микрофон отдаёт ровные нули (macOS без разрешения): предупреждение, один раз."""
        serve = Daemon(self)
        heard = serve.listen("mic")
        self.assertIn("ровную тишину", heard.wait(1)[0]["note"])
        late = serve.listen("mic")  # подписавшийся позже тоже узнаёт
        self.assertEqual(late.wait(1), heard.events)
        time.sleep(4)
        self.assertEqual(len(heard.events), 1)

    def test_quiet_live_mic_no_note(self):
        serve = Daemon(self, {"mic": bursts([], 5.0)})  # тишина, но живой микрофон шумит
        heard = serve.listen("mic")
        time.sleep(4)
        self.assertEqual(heard.events, [])

    def test_capture_note_reaches_clients(self):
        """Сообщение процесса захвата (сменился выход, вынут микрофон) доходит до клиентов (#247)."""
        serve = Daemon(self, {"mic": bursts([], 5.0)})
        heard = serve.listen("mic")
        with open(Path(heard.answer["paths"]["mic"]) / "notes", "a", encoding="utf-8", newline="\n") as notes:
            notes.write("внимание: микрофон отключён\n")
        self.assertEqual(heard.wait(1, 10), [{"note": "внимание: микрофон отключён"}])

    def test_stop_tells_subscribers_and_recording(self):
        serve = Daemon(self, {"mic": bursts([], 5.0)})
        clients = [serve.listen("mic"), serve.listen("mic", **RAW)]
        self.assertEqual(serve.call("stop"), {"ok": True})
        for client in clients:
            event, = client.wait(1)
            self.assertTrue(event["stopped"])
            self.assertIn("остановлен", event["error"])
            self.assertTrue(client.closed.wait(10))
        self.assertEqual(serve.process.wait(20), 0)
        self.assertEqual(serve.journal(), [])


if __name__ == "__main__":
    unittest.main()
