"""Звук в фоновом процессе: журнал, подписки, отсев эха - на подменном захвате."""

import io
import itertools
import os
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from typing import ClassVar
from unittest import mock

import numpy as np

from bormotograf.core import models
from bormotograf.service import hub
from bormotograf.system import journal
from bormotograf.voice import echo, stt
from tests import journalwriter
from tests.room import Room


def bursts(starts, total_s, level=0.3, length_s=0.6, seed=0):
    """Сигнал: шум-тишина и "фразы" шума с огибающей, по началам starts."""
    rng = np.random.default_rng(seed)
    out = rng.normal(0, 0.0005, int(total_s * stt.RATE)).astype(np.float32)
    for s in starts:
        a, n = int(s * stt.RATE), int(length_s * stt.RATE)
        env = np.abs(np.sin(np.linspace(0, 6 * np.pi, n))) * level  # слоги - меняющаяся громкость
        out[a:a + n] += (rng.normal(0, 1, n) * env).astype(np.float32)
    return out


def voiced(starts, total_s, f0, level=0.3, seed=0):
    """Как голос: гармоники плавающей высоты со слогами.

    Шум против шума и строго периодичный тон подавитель эха различает плохо:
    задержку эха по ним не оценить.
    """
    rng = np.random.default_rng(seed)
    n = int(total_s * stt.RATE)
    t = np.arange(n) / stt.RATE
    contour = f0 * (1 + 0.25 * np.sin(2 * np.pi * 2.3 * t + rng.uniform(0, 6)) + 0.1 * np.sin(2 * np.pi * 5.1 * t))
    phase = 2 * np.pi * np.cumsum(contour) / stt.RATE
    x = sum(np.sin(k * phase + rng.uniform(0, 6)) / k for k in range(1, 25)) + rng.normal(0, 0.05, n)
    env = np.convolve(np.abs(bursts(starts, total_s, level=1, seed=seed)), np.ones(160) / 160, mode="same")
    return (x * env * level / np.max(np.abs(x)) * 3).astype(np.float32)


class FakeCapture:
    """Как процесс захвата: пишет заданный сигнал в журнал в реальном времени.

    Сигналы идут по общим часам (world - их начало), как звук в комнате:
    устройство, открытое позже других, не слышит того, что было до него.
    Иначе под нагрузкой микрофон, открытый на 0.8 с позже выхода, слышал бы
    "эхо" с такой задержкой - в жизни так не бывает.
    """

    signals: ClassVar[dict] = {}
    fail = None
    opened: ClassVar[list] = []
    rate = stt.RATE
    world = None
    stall: ClassVar[dict] = {}  # kind -> (с какой секунды сигнала, на сколько): захват замер и догоняет

    def __init__(self, kind, spec, host, path, flags=()):
        self.kind, self.path, self.flags = kind, path, flags
        if FakeCapture.world is None:
            FakeCapture.world = time.time()
        self.stop = threading.Event()
        self.closed = False
        FakeCapture.opened.append(self)
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        if FakeCapture.fail:
            journalwriter.fail(self.path, FakeCapture.fail)
            return
        rate = FakeCapture.rate
        writer = journalwriter.Writer(self.path, f"fake {self.kind}", rate)
        self.t0 = t0 = FakeCapture.world
        signal = FakeCapture.signals[self.kind]
        if rate != stt.RATE:  # как настоящий захват: 48 кГц
            signal = np.repeat(signal, rate // stt.RATE)
        frame = stt.FRAME * rate // stt.RATE
        late = int((time.time() - t0) * rate) // frame * frame  # открыт позже начала: начало не слышно
        stall_at, stall_s = FakeCapture.stall.get(self.kind, (None, 0))
        for i in range(late, len(signal) - frame + 1, frame):
            if self.stop.is_set():
                break
            if stall_at is not None and i >= stall_at * rate:
                stall_at = None
                time.sleep(stall_s)
            writer.write(signal[i:i + frame])
            delay = t0 + (i + frame) / rate - time.time()
            if delay > 0:
                time.sleep(delay)
        while not self.stop.is_set():  # тишина, пока не закроют
            writer.write(np.zeros(frame, dtype=np.float32))
            time.sleep(stt.FRAME / stt.RATE)
        writer.close()

    def alive(self):
        return self.thread.is_alive()

    def close(self):
        self.closed = True
        self.stop.set()
        self.thread.join(2)


class JournalTest(unittest.TestCase):
    def test_notes_only_new(self):
        """Читатель получает сообщения, записанные при нём, каждое один раз."""
        with tempfile.TemporaryDirectory() as tmp:
            writer = journalwriter.Writer(tmp, "fake")
            writer.note("старое")
            reader = journal.Reader(tmp)
            self.assertEqual(reader.notes(), [])
            writer.note("выход сменился")
            writer.note("микрофон отключён")
            self.assertEqual(reader.notes(), ["выход сменился", "микрофон отключён"])
            self.assertEqual(reader.notes(), [])
            writer.close()

    def test_write_json_whole(self):
        """Читатель state.json никогда не видит файл пустым: запись - подменой."""
        import json

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            models.write_json(path, {"position": 0})
            stop, broken = threading.Event(), []

            def writer():
                for i in range(1, 400):
                    models.write_json(path, {"position": i * 1000})
                stop.set()

            thread = threading.Thread(target=writer)
            thread.start()
            while not stop.is_set():
                try:
                    json.loads(path.read_text(encoding="utf-8"))
                except ValueError as error:
                    broken.append(error)
                except OSError:
                    pass  # Windows: файл в момент подмены
            thread.join()
            self.assertEqual(broken, [])
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"position": 399000})
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["state.json"])

    def test_write_json_from_two_threads(self):
        """state.json пишут поток источника и поток фраз: у каждого свой временный файл."""
        import json

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            models.write_json(path, {"position": 0})
            errors, done = [], threading.Event()

            def writer(base):
                try:
                    for i in range(300):
                        models.write_json(path, {"position": base + i})
                except OSError as error:  # при общем временном файле - FileNotFoundError у одного из потоков
                    errors.append(error)

            def reader():
                while not done.is_set():
                    try:
                        json.loads(path.read_text(encoding="utf-8"))
                    except ValueError as error:
                        errors.append(error)
                    except OSError:
                        pass  # Windows: файл в момент подмены

            threads = [threading.Thread(target=writer, args=(base,)) for base in (0, 10 ** 6)]
            watching = threading.Thread(target=reader)
            watching.start()
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            done.set()
            watching.join()
            self.assertEqual(errors, [])

    def test_downsampler_chunking_and_band(self):
        rng = np.random.default_rng(5)
        x = rng.normal(0, 0.1, 48000).astype(np.float32)
        whole = journal.Downsampler(3)(x)
        down = journal.Downsampler(3)
        parts = np.concatenate([down(x[a:b]) for a, b in ((0, 1000), (1000, 1001), (1001, 30000), (30000, 48000))])
        self.assertEqual(len(whole), 16000)
        self.assertLess(np.max(np.abs(whole - parts)), 1e-5)  # куски не влияют на результат
        empty = journal.Downsampler(3)
        self.assertEqual(sum(len(empty(np.zeros(0, np.float32))) for _ in range(10)), 0)  # опрос пустого журнала
        t = np.arange(48000) / 48000
        low = journal.Downsampler(3)(np.sin(2 * np.pi * 1000 * t).astype(np.float32))
        high = journal.Downsampler(3)(np.sin(2 * np.pi * 12000 * t).astype(np.float32))
        self.assertGreater(np.std(low[100:]), 0.6)  # 1 кГц проходит
        self.assertLess(np.std(high[100:]), 0.05)  # 12 кГц выше новой половины - не наложится


    def test_write_read_and_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = journalwriter.Writer(Path(tmp) / "mic", "тест")
            t0 = time.time()
            signal = np.linspace(-0.5, 0.5, stt.RATE * 2).astype(np.float32)
            for i in range(0, len(signal), stt.FRAME):
                # часы как у захвата в реальном времени: кадр пишется, когда он записан
                with mock.patch.object(journal.time, "time", return_value=t0 + (i + stt.FRAME) / stt.RATE):
                    w.write(signal[i:i + stt.FRAME])
            r = journal.Reader(Path(tmp) / "mic")
            data = r.read(10 * stt.RATE)
            self.assertEqual(len(data), len(signal))
            self.assertLess(np.max(np.abs(data - signal)), 1e-3)
            self.assertAlmostEqual(r.time_of(0), t0, delta=0.001)
            self.assertAlmostEqual(r.index_of(t0 + 1), stt.RATE, delta=2)  # отметки - с точностью 0.1 мс
            window = r.audio(r.time_of(stt.RATE), r.time_of(stt.RATE) + 0.5)
            self.assertEqual(len(window), stt.RATE // 2)
            self.assertEqual(r.info()["name"], "тест")
            w.close()
            self.assertTrue(r.ended())


    def test_time_after_device_stall(self):
        """Windows: устройство отдаёт первый кадр и замолкает почти на секунду - время дальше ровное."""
        with tempfile.TemporaryDirectory() as tmp:
            w = journalwriter.Writer(Path(tmp) / "mic", "тест")
            t0, stall = time.time(), 0.9
            frame = np.zeros(stt.FRAME, dtype=np.float32)
            for k in range(15 * stt.RATE // stt.FRAME):
                i = k * stt.FRAME
                now = t0 + (i + stt.FRAME) / stt.RATE + (stall if k else 0)
                with mock.patch.object(journal.time, "time", return_value=now):
                    w.write(frame)
            r = journal.Reader(Path(tmp) / "mic")
            for second in range(2, 14):
                i = second * stt.RATE
                self.assertAlmostEqual(r.time_of(i), t0 + stall + i / stt.RATE, delta=0.01)
            w.close()

    def test_time_with_late_marks(self):
        """Загруженная машина: кадры иногда пишутся на 80 мс позже (#98) - время с первых секунд не скачет.

        Время спрашивается по ходу записи, как у рабочего процесса: есть только уже записанные отметки.
        """
        with tempfile.TemporaryDirectory() as tmp:
            w = journalwriter.Writer(Path(tmp) / "mic", "тест")
            r = journal.Reader(Path(tmp) / "mic")
            t0 = time.time()
            frame = np.zeros(stt.FRAME, dtype=np.float32)
            for k in range(3 * stt.RATE // stt.FRAME):
                end = (k + 1) * stt.FRAME
                late = 0.08 if k % 5 == 4 else 0  # в том числе отметка первой секунды (кадр 34)
                with mock.patch.object(journal.time, "time", return_value=t0 + end / stt.RATE + late):
                    w.write(frame)
                if end >= stt.RATE // 2:
                    self.assertAlmostEqual(r.time_of(end), t0 + end / stt.RATE, delta=0.01, msg=f"сэмпл {end}")
            w.close()

    def test_time_after_capture_catch_up(self):
        """Захват замер на 0.6 с после первого кадра и догнал пачкой кадров (#204): время не уходит вперёд.

        Время спрашивается по ходу записи: в первые секунды отметок пачки больше, чем ровных.
        """
        with tempfile.TemporaryDirectory() as tmp:
            w = journalwriter.Writer(Path(tmp) / "mic", "тест")
            r = journal.Reader(Path(tmp) / "mic")
            t0, stall = time.time(), 0.6
            frame = np.zeros(stt.FRAME, dtype=np.float32)
            for k in range(3 * stt.RATE // stt.FRAME):
                end = (k + 1) * stt.FRAME
                written = t0 + end / stt.RATE
                if k:  # кадры, записанные за время замирания, пишутся разом, когда захват ожил
                    written = max(written, t0 + stt.FRAME / stt.RATE + stall)
                with mock.patch.object(journal.time, "time", return_value=written):
                    w.write(frame)
                if written - t0 > stall + 0.1:
                    self.assertAlmostEqual(r.time_of(0), t0, delta=0.01, msg=f"сэмпл {end}")
                    self.assertAlmostEqual(r.time_of(end), t0 + end / stt.RATE, delta=0.01, msg=f"сэмпл {end}")
            w.close()

    def test_audio_window_before_journal(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = journalwriter.Writer(Path(tmp) / "out", "тест")
            t0 = time.time()
            for k in range(20):  # часы как у захвата: кадр пишется, когда он записан
                with mock.patch.object(journal.time, "time", return_value=t0 + (k + 1) * stt.FRAME / stt.RATE):
                    w.write(np.full(stt.FRAME, 0.5, dtype=np.float32))
            r = journal.Reader(Path(tmp) / "out")
            self.assertFalse(r.audio(t0 - 5, t0 - 4).any())  # целиком до начала - тишина
            part = r.audio(t0 - 0.1, t0 + 0.1)
            self.assertAlmostEqual(len(part), int(0.2 * stt.RATE), delta=1)
            self.assertFalse(part[:stt.RATE // 20].any())
            self.assertAlmostEqual(float(part[-1]), 0.5, delta=0.01)
            w.close()


class OldWindowTest(unittest.TestCase):
    def test_window_in_deleted_segment_is_silence(self):
        """Окно в уже удалённом сегменте журнала - тишина, а не звук более позднего времени."""
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(journal, "SEGMENT_S", 1), \
                mock.patch.object(journal, "KEEP_SEGMENTS", 2):
            w = journalwriter.Writer(Path(tmp) / "mic", "тест")
            for second in range(5):  # в каждой секунде свой уровень: 0.1, 0.2, ...
                for _ in range(stt.RATE // stt.FRAME + 1):
                    w.write(np.full(stt.FRAME, (second + 1) / 10, dtype=np.float32))
            r = journal.Reader(Path(tmp) / "mic")
            oldest = r._oldest_segment()
            self.assertGreater(oldest, 0)  # начало журнала удалено
            self.assertFalse(r.samples(0, stt.RATE // 2).any())
            kept = r.samples(oldest * stt.RATE + 1000, 2000)
            self.assertGreater(float(kept.min()), 0.05)  # сохранённый сегмент читается как раньше
            edge = r.samples(oldest * stt.RATE - 1000, 2000)  # окно через границу: тишина, затем звук
            self.assertFalse(edge[:900].any())
            self.assertGreater(float(edge[-500:].min()), 0.05)
            w.close()


class HubTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        patcher = mock.patch.object(journal, "root", return_value=Path(self.tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)
        FakeCapture.signals, FakeCapture.fail, FakeCapture.opened, FakeCapture.rate = {}, None, [], stt.RATE
        FakeCapture.world, FakeCapture.stall = None, {}
        self.playback = False
        self.hub = hub.Hub(lambda samples, asr: f"фраза {len(samples) * 10 // stt.RATE / 10:.1f}",
                           lambda start, end, host=None: self.playback, FakeCapture)
        self.addCleanup(self.hub.close)
        self.events = []
        self.got = threading.Condition()

    def send(self, event):
        with self.got:
            self.events.append(event)
            self.got.notify_all()

    def wait_events(self, seconds=None, hub_=None):
        """События, когда весь сигнал прочитан и все отрезанные фразы отданы.

        Тогда можно проверять и то, чего не пришло. seconds - прежнее фиксированное ожидание,
        теперь не нужно: на медленной машине фразы приходят позже, и тест падал.
        """
        h = hub_ or self.hub
        deadline = time.time() + 30
        while time.time() < deadline:
            sources = list(h.sources.values())
            if sources and h.phrases.empty() and all(self._processed(s) for s in sources):
                break
            time.sleep(0.05)
        with self.got:
            return list(self.events)

    def until(self, condition, timeout=20):
        deadline = time.time() + timeout
        while not condition():
            self.assertLess(time.time(), deadline, "не дождались")
            time.sleep(0.02)

    @staticmethod
    def _processed(source):
        """Сигнал источника прочитан с секундой тишины после (конец фразы), фразы отданы."""
        signal = FakeCapture.signals.get(source.kind)
        if signal is None:
            return True
        native = len(signal) * FakeCapture.rate // stt.RATE + FakeCapture.rate  # + 1 с тишины
        with source.inflight_lock:
            pending = bool(source.inflight)
        return source.position >= native and not pending

    def wait_count(self, count, seconds):
        """Не меньше count событий или сколько пришло за seconds: на медленной машине - дольше."""
        with self.got:
            self.got.wait_for(lambda: len(self.events) >= count, seconds)
            return list(self.events)

    def test_mic_opened_before_output(self):
        # macOS: микрофон блютуз-наушников молчит, если process tap их выхода открыт раньше (#244)
        FakeCapture.signals = {"mic": bursts([], 0.5), "out": bursts([], 0.5)}
        self.hub.subscribe([("out", None, None), ("mic", None, None)], self.send)
        self.assertEqual([capture.kind for capture in FakeCapture.opened], ["mic", "out"])

    def test_mic_phrases_delivered_and_device_closed(self):
        FakeCapture.signals = {"mic": bursts([0.5, 1.8], 3.0)}
        sid, names, _ = self.hub.subscribe([("mic", None, None)], self.send)
        self.assertEqual(names, {"mic": "fake mic"})
        events = self.wait_count(2, 15)
        self.assertEqual([e["who"] for e in events], ["mic", "mic"])
        self.assertLess(events[0]["t"], events[1]["t"])
        self.hub.unsubscribe(sid)
        self.assertTrue(FakeCapture.opened[0].closed)  # микрофон закрыт без подписчиков
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [])  # журнал звука удалён

    def test_48k_journal(self):
        FakeCapture.rate = 48000
        FakeCapture.signals = {"mic": bursts([0.5, 1.8], 3.0)}
        self.hub.subscribe([("mic", None, None)], self.send)
        events = self.wait_events()
        self.assertEqual([e["who"] for e in events], ["mic", "mic"])
        t0 = FakeCapture.opened[0].t0  # время по журналу 48 кГц: начало фразы - за 0-0.4 с до вспышки
        self.assertTrue(0.1 <= events[0]["t"] - t0 <= 0.5 and 1.4 <= events[1]["t"] - t0 <= 1.8,
                        [e["t"] - t0 for e in events])
        lengths = [float(e["text"].split()[1]) for e in events]  # распознаванию - звук в 16 кГц, без лишних сэмплов
        self.assertTrue(all(0.6 <= x <= 1.8 for x in lengths), lengths)

    def test_echo_of_out_in_mic_dropped(self):
        out = bursts([0.5, 1.8], 3.0, seed=1)
        delay = int(0.12 * stt.RATE)
        mic = np.concatenate([np.zeros(delay, np.float32), out[:-delay] * 0.4]) + bursts([], 3.0, seed=2)
        FakeCapture.signals = {"out": out, "mic": mic.astype(np.float32)}
        self.hub.subscribe([("out", None, None), ("mic", None, None)], self.send)
        events = self.wait_events()
        self.assertEqual([e["who"] for e in events], ["out", "out"])  # эхо в микрофоне отсеяно

    def test_echo_dropped_in_adopted_backlog(self):
        """Новый рабочий процесс подхватил микрофон и выход с накопленным звуком: эхо в нём вычитается
        с первого сэмпла, хотя микрофон подхвачен раньше выхода."""
        out = bursts([0.5, 1.8], 5.0, seed=1)
        mic = Room(coupling=0.3).mic(out, bursts([2.9], 5.0, seed=3))
        adopt = []
        begin = time.time() - 5
        for kind, sound in (("mic", mic), ("out", out)):
            path = Path(self.tmp.name) / kind
            writer = journalwriter.Writer(path, kind)
            for k in range(0, len(sound) - stt.FRAME + 1, stt.FRAME):
                writer.write(sound[k:k + stt.FRAME], begin + (k + stt.FRAME) / stt.RATE)
            writer.close()
            adopt.append({"kind": kind, "path": str(path)})
        with mock.patch.object(hub, "SupervisedCapture") as capture:
            capture.return_value.alive.return_value = True
            adopted = hub.Hub(lambda samples, asr: "фраза", lambda start, end, host=None: False, FakeCapture,
                              adopt=adopt)
            self.addCleanup(adopted.close)
            adopted.subscribe([("mic", None, None), ("out", None, None)], self.send, since=0)
            self.until(lambda: sum(s.position for s in list(adopted.sources.values())) >= 2 * 5 * stt.RATE - 960)
            events = self.wait_count(3, 5)
        self.assertEqual(sorted(e["who"] for e in events), ["mic", "out", "out"])

    def test_echo_dropped_when_out_lags(self):
        """Захват выхода замер на 0.8 с перед второй фразой (#97): микрофон ждёт образец, а не берёт тишину."""
        FakeCapture.stall = {"out": (1.6, 0.8)}
        self.test_echo_of_out_in_mic_dropped()

    def test_own_speech_with_out_kept(self):
        FakeCapture.signals = {"out": bursts([0.4], 3.0, seed=1), "mic": bursts([1.6], 3.0, seed=3)}
        self.hub.subscribe([("out", None, None), ("mic", None, None)], self.send)
        events = self.wait_count(2, 15)
        self.assertEqual(sorted(e["who"] for e in events), ["mic", "out"])

    def test_agent_voice_dropped(self):
        FakeCapture.signals = {"mic": bursts([0.5], 2.0)}
        self.playback = True
        self.hub.subscribe([("mic", None, None)], self.send)
        self.assertEqual(self.wait_events(), [])

    def agent_echo(self, user_at=None, coupling=0.15, user_level=0.15, interrupt=False, agent_s=2.4, out=False,
                   agent_on_out=True):
        """Агент играет agent_s с "речи" с 0.5 с; микрофон слышит её из динамиков (и пользователя).

        Эхо на 10 дБ тише пользователя: при равной громкости AEC3 глушит и его.
        out - выход той же машины ещё и слушается (live, record): образец подавителю - звук выхода.
        """
        agent = voiced(list(np.arange(0.0, agent_s - 0.5, 0.6)), agent_s, 120, seed=4)
        start = int(0.5 * stt.RATE)
        mic = bursts([], 5.0, seed=5)
        if user_at is not None:
            mic += voiced([user_at], 5.0, 210, level=user_level, seed=5)
        # эхо через комнату: задержка 40 мс, отражения и отзвук (tests/room.py)
        mic[start:start + len(agent)] += Room(coupling=coupling, rt60_s=0.3, reverb_db=-6.0, seed=3).echo(agent)
        FakeCapture.signals = {"mic": mic.astype(np.float32)}
        if out:  # голос агента играет на выходе: его пишет и захват выхода
            sound = np.zeros(int(5.0 * stt.RATE), dtype=np.float32)
            if agent_on_out:  # иначе say играет на другом устройстве, а слушается этот выход
                sound[start:start + len(agent)] = agent
            FakeCapture.signals["out"] = sound
            self.hub.subscribe([("out", None, None)], lambda event: None, raw=True)
        self.playback = True  # отметки воспроизведения: агент говорит
        self.hub.subscribe([("mic", None, None)], self.send, interrupt=interrupt)
        self.hub.played(agent, stt.RATE, start=FakeCapture.opened[0].t0 + 0.5)
        return self.wait_events()

    def stop_like_server(self, stopped, record=lambda host: host):
        """on_interrupt, как у сервера: ответ смолкает (hub.stopped), и перебивать больше нечего.

        Без stopped() ответ в тесте звучал бы дальше, и речь пользователя ещё через окно
        перебивания (0.45 с) перебивала бы снова - на медленном раннере так и было (#126).
        """
        def on_interrupt(host):
            stopped.append(record(host))
            self.hub.stopped(host)

        self.hub.on_interrupt = on_interrupt

    def test_interrupt_when_user_speaks(self):
        stopped = []
        self.stop_like_server(stopped, lambda host: time.time() - FakeCapture.world)
        events = self.agent_echo(user_at=2.5, interrupt=True, agent_s=4.0)
        self.assertEqual(len(stopped), 1, stopped)
        # не раньше речи пользователя (2.5 с) и пока ответ ещё звучит (до 4.5 с): точнее по настенным
        # часам на загруженной машине не проверить (#164)
        self.assertTrue(2.6 < stopped[0] < 4.5, stopped)
        self.assertEqual([e["who"] for e in events], ["mic"])

    def test_interrupt_on_quiet_mic(self):
        stopped = []
        self.stop_like_server(stopped)
        self.agent_echo(user_at=2.5, coupling=0.0066, user_level=0.021, interrupt=True, agent_s=4.0)
        self.assertEqual(len(stopped), 1, stopped)

    def test_agent_alone_not_interrupted(self):
        stopped = []
        self.hub.on_interrupt = stopped.append
        self.assertEqual(self.agent_echo(interrupt=True, agent_s=4.0), [])
        self.assertEqual(stopped, [])

    def test_agent_alone_on_quiet_mic_not_interrupted(self):
        stopped = []
        self.hub.on_interrupt = stopped.append
        self.assertEqual(self.agent_echo(coupling=0.0066, interrupt=True, agent_s=4.0), [])
        self.assertEqual(stopped, [])

    def test_interrupt_while_out_listened(self):
        """Выход той же машины слушается (live, record): перебивание всё равно работает (#131)."""
        stopped = []
        self.stop_like_server(stopped)
        events = self.agent_echo(user_at=2.5, interrupt=True, agent_s=4.0, out=True)
        self.assertEqual(len(stopped), 1, stopped)
        # и фраза, которой перебили, дошла: отсев по времени воспроизведения её не выбросил
        self.assertEqual([e["who"] for e in events], ["mic"])

    def test_agent_alone_while_out_listened_not_interrupted(self):
        stopped = []
        self.hub.on_interrupt = stopped.append
        self.agent_echo(interrupt=True, agent_s=4.0, out=True)
        self.assertEqual(stopped, [])

    def test_agent_not_on_listened_out_does_not_interrupt_itself(self):
        """Слушается выход, а say играет на другом устройстве: эхо агента - не перебивание."""
        stopped = []
        self.hub.on_interrupt = stopped.append
        self.agent_echo(interrupt=True, agent_s=4.0, out=True, agent_on_out=False)
        self.assertEqual(stopped, [])

    def weak_canceller(self, db):
        """Подавитель, который почти не сходится (Mac mini, гарнитура на столе, #92): срезает db дБ."""
        patcher = mock.patch.dict(os.environ, BORMOTOGRAF_FAKE_CANCELLER=str(db))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_agent_alone_with_weak_canceller_not_interrupted(self):
        """Эхо, которое подавитель не срезал, - не перебивание: микрофон не громче ожидаемого эха (#92)."""
        stopped = []
        self.hub.on_interrupt = stopped.append
        self.weak_canceller(3)
        self.agent_echo(interrupt=True, agent_s=4.0)
        self.assertEqual(stopped, [])

    def test_interrupt_with_weak_canceller(self):
        """Подавитель не сходится, а пользователь громче эха на 10 дБ - перебивание слышно (#92)."""
        stopped = []
        self.stop_like_server(stopped)
        self.weak_canceller(3)
        self.agent_echo(user_at=2.5, interrupt=True, agent_s=4.0)
        self.assertEqual(len(stopped), 1, stopped)

    def test_voice_filter(self):
        """chat --voice: только фразы голосом человека из справочника."""
        me, other = np.eye(4, dtype=np.float32)[:2]
        # "отпечаток" фразы - по её длине: короткая (0.6 с речи) - я, длинная (1.5 с) - коллега
        self.hub.embed = lambda samples: me if len(samples) < 1.6 * stt.RATE else other
        FakeCapture.signals = {"mic": bursts([0.5], 5.0) + bursts([2.5], 5.0, length_s=1.5, seed=7)}
        with mock.patch("bormotograf.voice.speakers.load_reference", return_value={"Я Сам": [me.tolist()]}):
            with self.assertRaises(SystemExit):
                self.hub.subscribe([("mic", None, None)], self.send, voice="Кто-то")
            mine, everything = [], []
            self.hub.subscribe([("mic", None, None)], mine.append, voice="я сам")
            self.hub.subscribe([("mic", None, None)], everything.append)
            self.wait_events()  # весь сигнал прочитан, фразы отданы
        self.assertEqual(len(everything), 2, everything)
        self.assertEqual([e["t"] for e in mine], [everything[0]["t"]])

    def test_missed_phrases_for_voice_subscriber(self):
        """Клиент с voice вернулся после перезапуска: фразам, распознанным без него, отпечаток
        считается при досылке - раньше они отбрасывались все."""
        me, other = np.eye(4, dtype=np.float32)[:2]
        self.hub.embed = lambda samples: me if len(samples) < 1.6 * stt.RATE else other
        FakeCapture.signals = {"mic": bursts([0.5], 5.0) + bursts([2.5], 5.0, length_s=1.5, seed=7)}
        self.hub.subscribe([("mic", None, None)], self.send)  # без voice: отпечатки не считаются
        everything = self.wait_count(2, 15)
        self.assertEqual(len(everything), 2, everything)
        mine = []
        with mock.patch("bormotograf.voice.speakers.load_reference", return_value={"Я Сам": [me.tolist()]}):
            self.hub.subscribe([("mic", None, None)], mine.append, since=0, voice="Я Сам")
        self.assertEqual([e["t"] for e in mine], [everything[0]["t"]])

    def test_agent_voice_subtracted(self):
        self.assertEqual(self.agent_echo(), [])

    def test_agent_echo_dropped_when_canceller_fails(self):
        """Подавитель почти не вычитает эхо (динамики ноутбука по ssh, #181): без перебивания
        фразы, пришедшиеся на ответ, отбрасываются по времени ответа, а не проходят речью."""
        self.weak_canceller(0)
        self.assertEqual(self.agent_echo(), [])

    def test_broken_ear_restarted(self):
        """Разбор упал: запускается заново с того же места, фразы не теряются и не повторяются."""
        FakeCapture.signals = {"mic": bursts([0.5, 2.8], 4.5)}
        with mock.patch.object(hub, "EAR_RETRY_S", 0), redirect_stderr(io.StringIO()) as err:
            self.hub.subscribe([("mic", None, None)], self.send)
            self.assertEqual(len(self.wait_count(1, 15)), 1)
            source = next(iter(self.hub.sources.values()))
            self.until(lambda: source.safe > 0.8 * stt.RATE)
            source.ear.proc.kill()
            events = self.wait_events()
        self.assertEqual(err.getvalue().count("запускаю заново"), 1)
        starts = [e["t"] - FakeCapture.opened[0].t0 for e in events]
        self.assertEqual(len(starts), 2, starts)
        self.assertAlmostEqual(starts[1], 2.6, delta=0.3)

    def test_ear_broken_at_once_is_error(self):
        """Разбор падает сразу: клиентам - ошибка, а не бесконечные перезапуски."""
        FakeCapture.signals = {"mic": bursts([], 3.0)}
        with redirect_stderr(io.StringIO()):
            self.hub.subscribe([("mic", None, None)], self.send)
            source = next(iter(self.hub.sources.values()))
            self.until(lambda: source.ear)
            source.ear.proc.kill()
            events = self.wait_count(1, 10)
        source.thread.join(5)  # ошибка приходит клиентам раньше, чем закрыт источник
        self.assertIn("разбор звука завершился", events[0]["error"])
        self.assertTrue(FakeCapture.opened[0].closed)

    def test_user_interrupting_agent_heard(self):
        events = self.agent_echo(user_at=2.0, interrupt=True)
        self.assertEqual([e["who"] for e in events], ["mic"])  # раньше пропадала вместе с голосом агента
        self.assertAlmostEqual(events[0]["t"] - FakeCapture.opened[0].t0, 2.0, delta=0.4)

    def test_user_on_quiet_mic_heard(self):
        # тихий микрофон: пользователь на 23 дБ тише цифрового образца голоса агента
        events = self.agent_echo(user_at=2.0, coupling=0.0066, user_level=0.021, interrupt=True)
        self.assertEqual([e["who"] for e in events], ["mic"])

    def test_very_quiet_mic_raised(self):
        """Речь около -55 дБ (гарнитура на столе, #99): слышна, распознаватель получает её поднятой;
        с флагом nogain - как раньше, ниже границы -50 дБ."""
        levels = []

        def recognize(samples, asr):
            levels.append(stt.loud_db([stt.level_db(f) for f in samples[:len(samples) // stt.FRAME * stt.FRAME]
                                       .reshape(-1, stt.FRAME)]))
            return "фраза"

        signal = (bursts([1.5], 4.0, level=0.0025, seed=1) * 0.5).astype(np.float32)
        for flags, heard in (((), True), (("nogain",), False)):
            with self.subTest(flags=flags):
                self.hub.close()
                self.setUp()
                self.hub.recognize = recognize
                levels.clear()
                FakeCapture.signals = {"mic": signal}
                self.hub.subscribe([("mic", None, None)], self.send, mic_flags=flags)
                events = self.wait_events()
                self.assertEqual(len(events), int(heard))
                if heard:
                    self.assertAlmostEqual(levels[0], stt.GAIN_TARGET_DB, delta=3)

    def test_system_volume_follows_phrases(self):
        """--mic-gain system: регулятор громкости входа получает уровень каждой фразы и возвращает
        громкость, когда микрофон перестают слушать (#99)."""
        from bormotograf.voice import micvolume

        made = []

        class FakeVolume:
            def __init__(self, mic=None, host=None, note=None):
                self.levels, self.closed = [], False
                made.append(self)

            def observe(self, level, peak):
                self.levels.append((level, peak))

            def close(self):
                self.closed = True

        FakeCapture.signals = {"mic": (bursts([1.5], 4.0, level=0.0025, seed=1) * 0.5).astype(np.float32)}
        with mock.patch.object(micvolume, "SystemVolume", FakeVolume):
            self.hub.subscribe([("mic", None, None)], self.send, mic_flags=("sysgain",))
            self.assertEqual(len(self.wait_events()), 1)
            self.hub.close()
        volume, = made
        level, peak = volume.levels[0]
        self.assertLess(level, -45)  # уровень сырой речи, а не поднятой
        self.assertGreater(peak, 0)
        self.assertTrue(volume.closed)

    def test_agent_voice_on_quiet_mic_subtracted(self):
        self.assertEqual(self.agent_echo(coupling=0.0066), [])

    def test_cut_when_sound_stopped(self):
        """Перебили: образец обрезается не в момент обнаружения, а когда звук смолк, с буфером устройства (#86)."""
        from bormotograf.system import audio

        stopped = []
        self.hub.on_interrupt = stopped.append
        now = time.time()
        self.hub.said.add(None, now, np.ones(10 * stt.RATE, np.float32), "ответ " * 50)
        self.hub.interrupt(None, now + 2)
        self.assertEqual(stopped, [None])
        length = lambda: len(self.hub.said.recent(None)[0][1]) / stt.RATE
        self.assertEqual(length(), 10)  # ещё звучит - не обрезан
        self.hub.stopped(None, now + 2.3)
        self.assertAlmostEqual(length(), 2.3 + audio.PLAY_BUFFER_S, delta=0.001)

    def test_said_reference(self):
        said = echo.Said()
        voice = np.ones(stt.RATE, dtype=np.float32)
        now = time.time()
        said.add(None, now - 200, voice)
        said.add(None, now, voice)
        self.assertEqual([start for start, _ in said.recent(None)], [now])  # давнее забыто
        self.assertEqual(said.recent("laptop"), [])  # другая машина
        resampled = echo.to_rate(np.sin(np.arange(22050) * 2 * np.pi * 440 / 22050), 22050)
        self.assertEqual(len(resampled), stt.RATE)

    def test_agent_words_dropped(self):
        self.assertTrue(echo.repeats("Сейчас я расскажу, как устроен", "Сейчас я расскажу, как устроен фоновый процесс."))
        self.assertFalse(echo.repeats("Плюс добавила задачку по", "Сейчас я расскажу, как устроен фоновый процесс."))
        self.assertFalse(echo.repeats("стоп", ""))
        # искажённое эхо: распознаватель поменял окончание (#92, лаптоп по --ssh)
        self.assertTrue(echo.repeats("Готова.", "Готово. Я прогнал все тесты."))
        self.assertTrue(echo.repeats("Я прогнала все тест", "Готово. Я прогнал все тесты."))
        # а ответ пользователя словами агента - не эхо
        self.assertFalse(echo.repeats("Да, сделай отчёт", "Сделать отчёт за неделю?"))
        self.assertFalse(echo.repeats("Нет", "Нету данных."))  # короткие слова - только точно
        said = echo.Said()
        now = time.time()
        said.add(None, now, np.zeros(stt.RATE, np.float32), "Привет.")
        self.assertEqual(said.text(None, now + 0.5, now + 1.4), "Привет.")  # эхо доходит с задержкой
        self.assertEqual(said.text(None, now + 1.2, now + 3), "")  # пользователь повторяет подсказку после неё
        # длинный ответ: фраза в его середине сравнивается только со словами около неё (#18)
        answer = "Сначала соберу проект. " * 4 + "Нет, не так делать не надо." + " Потом прогоню тесты." * 4
        said.add(None, now + 10, np.zeros(20 * stt.RATE, np.float32), answer)
        middle = said.text(None, now + 12, now + 13)
        self.assertIn("соберу", middle)
        self.assertNotIn("не так", middle)
        self.assertFalse(echo.repeats("Нет, не так.", middle))  # пользователь перебил - его реплика остаётся
        self.assertIn("не так", said.text(None, now + 19, now + 21))  # а эхо этих слов отсеется
        said.cut(None, now + 15)
        self.assertNotIn("Потом", said.text(None, now + 14, now + 15.5))  # оборванного нет и в тексте
        FakeCapture.signals = {"mic": bursts([0.5], 2.0)}
        self.hub.subscribe([("mic", None, None)], self.send)
        self.hub.said.add(None, FakeCapture.opened[0].t0, np.zeros(stt.RATE, np.float32), "фраза 1.0, фраза 1.5")
        self.assertEqual(self.wait_events(), [])  # распознана "фраза 1.x" - слова агента

    def test_saved_position_waits_for_recognition(self):
        import json

        gate = threading.Event()
        slow = hub.Hub(lambda samples, asr: gate.wait(10) and "фраза", lambda a, b, host=None: False, FakeCapture)
        self.addCleanup(slow.close)
        FakeCapture.signals = {"mic": bursts([0.5], 2.5)}
        slow.subscribe([("mic", None, None)], self.send)
        source = next(iter(slow.sources.values()))
        # фраза отрезана, распознавание стоит, а чтение ушло дальше
        self.until(lambda: source.inflight and source.position > stt.RATE * 2)
        time.sleep(0.6)  # state.json пишется не чаще двух раз в секунду
        saved = json.loads((source.path / "state.json").read_text())["position"]
        self.assertLessEqual(saved, int(0.5 * stt.RATE))  # новый рабочий начнёт до фразы
        self.assertGreater(source.position, stt.RATE * 2)  # хотя прочитано дальше
        gate.set()
        self.assertEqual([e["text"] for e in self.wait_events(hub_=slow)], ["фраза"])
        saved = json.loads((source.path / "state.json").read_text())["position"]
        self.assertGreater(saved, stt.RATE)  # фраза отдана - позиция ушла дальше (запись сразу)

    def test_state_saved_at_most_twice_a_second(self):
        """state.json - не на каждом круге чтения (около 33 раз в секунду), а не чаще двух раз (#76)."""
        writes = []
        real = models.write_json

        def counting(path, data, private=False):
            if Path(path).name == "state.json":
                writes.append(time.monotonic())
            real(path, data, private)

        FakeCapture.signals = {"mic": bursts([], 3.0)}
        with mock.patch.object(models, "write_json", counting):
            self.hub.subscribe([("mic", None, None)], self.send)
            time.sleep(3)
        self.assertGreaterEqual(len(writes), 2)
        # не чаще двух раз в секунду: промежутки, а не число записей - под нагрузкой они только длиннее (#164)
        gaps = [b - a for a, b in itertools.pairwise(writes)]
        self.assertGreaterEqual(min(gaps), 0.45, gaps)

    def test_capture_restarted_once_when_slow_to_open(self):
        """Устройство не открылось за START_TIMEOUT_S - захват заново, а не ошибка клиенту (#82)."""
        opened = []

        class HangsFirst(FakeCapture):
            def __init__(self, *args, **kwargs):
                opened.append(self)
                if len(opened) == 1:  # первый процесс захвата завис на открытии устройства
                    self.stop, self.closed = threading.Event(), False
                    self.thread = threading.Thread(target=self.stop.wait, daemon=True)
                    self.thread.start()
                    return
                super().__init__(*args, **kwargs)

        slow = hub.Hub(lambda samples, asr: "фраза", lambda start, end, host=None: False, HangsFirst)
        self.addCleanup(slow.close)
        FakeCapture.signals = {"mic": bursts([0.5], 2.0)}
        with mock.patch.object(hub, "START_TIMEOUT_S", 0.5), redirect_stderr(io.StringIO()) as err:
            *_, paths = slow.subscribe([("mic", None, None)], self.send)
        self.assertEqual(len(opened), 2)
        self.assertTrue(opened[0].stop.is_set())  # зависший закрыт
        self.assertIn("запускаю захват заново", err.getvalue())
        self.assertTrue(Path(paths["mic"]).is_dir())

    def test_second_subscriber_waits_for_restarted_capture(self):
        """Вторая подписка на источник, который ещё открывается заново (#82), получает имя
        устройства и путь нового журнала, а не "mic" и путь удалённого (#134)."""
        opened = []

        class HangsFirst(FakeCapture):
            def __init__(self, *args, **kwargs):
                opened.append(self)
                if len(opened) == 1:
                    self.stop, self.closed = threading.Event(), False
                    self.thread = threading.Thread(target=self.stop.wait, daemon=True)
                    self.thread.start()
                    return
                super().__init__(*args, **kwargs)

        slow = hub.Hub(lambda samples, asr: "фраза", lambda start, end, host=None: False, HangsFirst)
        self.addCleanup(slow.close)
        FakeCapture.signals = {"mic": bursts([0.5], 2.0)}
        second = {}
        with mock.patch.object(hub, "START_TIMEOUT_S", 0.5), redirect_stderr(io.StringIO()):
            first = threading.Thread(target=lambda: slow.subscribe([("mic", None, None)], self.send))
            first.start()
            self.until(lambda: slow.sources)  # источник уже есть, устройство ещё открывается
            _, second["names"], second["paths"] = slow.subscribe([("mic", None, None)], lambda event: None, raw=True)
            first.join(10)
        self.assertEqual(second["names"], {"mic": "fake mic"})
        self.assertTrue(Path(second["paths"]["mic"]).is_dir())

    def test_recording_alone_not_recognized(self):
        """Только запись (raw): фразы не режутся и не распознаются; появился chat - режутся (#83)."""
        recognized = []

        def recognize(samples, asr):
            recognized.append(len(samples))
            return "фраза"

        rec_hub = hub.Hub(recognize, lambda start, end, host=None: False, FakeCapture)
        self.addCleanup(rec_hub.close)
        FakeCapture.signals = {"mic": bursts([0.5, 3.0], 4.5)}
        raw = []
        rec_hub.subscribe([("mic", None, None)], raw.append, raw=True)
        source = next(iter(rec_hub.sources.values()))
        self.until(lambda: source.position >= 2.0 * FakeCapture.rate)  # первая фраза прошла под запись
        self.assertEqual(recognized, [])
        rec_hub.subscribe([("mic", None, None)], self.send)
        events = self.wait_events(hub_=rec_hub)
        self.assertEqual([e["text"] for e in events], ["фраза"])  # только вторая
        self.assertEqual(len(recognized), 1)

    def test_stop_tells_subscribers_and_recording(self):
        FakeCapture.signals = {"mic": bursts([], 2.0)}
        raw = []
        self.hub.subscribe([("mic", None, None)], self.send)
        self.hub.subscribe([("mic", None, None)], raw.append, raw=True)
        self.hub.close("остановлен")
        self.assertEqual([e.get("stopped") for e in self.events + raw], [True, True])

    def test_device_error(self):
        FakeCapture.fail = "нет устройства 'usb'"
        with self.assertRaises(SystemExit) as caught:
            self.hub.subscribe([("mic", "usb", None)], self.send)
        self.assertIn("usb", str(caught.exception))
        self.assertFalse(self.hub.listening())

    def test_device_error_reaches_concurrent_subscriber(self):
        """Устройство не открылось, а к источнику успел подписаться второй клиент: ему - ошибка,
        а не вечное ожидание фраз от источника, который никто не читает."""
        FakeCapture.signals = {"mic": bursts([], 2.0)}
        release, first_error = threading.Event(), []

        def wait_ready(source):
            release.wait(10)
            raise SystemExit("устройство mic не открылось")

        def first():
            try:
                self.hub.subscribe([("mic", None, None)], lambda event: None)
            except SystemExit as e:
                first_error.append(str(e))

        with mock.patch.object(hub.Source, "wait_ready", wait_ready):
            thread = threading.Thread(target=first)
            thread.start()
            deadline = time.time() + 5
            while not self.hub.sources and time.time() < deadline:
                time.sleep(0.01)
            second_error = []

            def second():  # источник уже открывает первый клиент: второй ждёт, чем кончится (#134)
                try:
                    self.hub.subscribe([("mic", None, None)], self.send)
                except SystemExit as e:
                    second_error.append(str(e))

            waiting = threading.Thread(target=second)
            waiting.start()
            release.set()
            thread.join(10)
            waiting.join(10)
        self.assertEqual(first_error, ["устройство mic не открылось"])
        self.assertEqual(second_error, ["устройство mic не открылось"])
        self.assertEqual(self.hub.sources, {})

    def test_recognizer_error_does_not_stop_phrases(self):
        """Модель не загрузилась (SystemExit "нет модели"): эта фраза пропала, следующие распознаются.

        Непойманный SystemExit молча завершал поток распознавания: фразы пропадали у всех клиентов."""
        calls = []

        def recognize(samples, asr):
            calls.append(asr)
            if len(calls) == 1:
                raise SystemExit("нет модели распознавания")
            return "фраза"

        broken = hub.Hub(recognize, lambda start, end, host=None: False, FakeCapture)
        self.addCleanup(broken.close)
        FakeCapture.signals = {"mic": bursts([0.5, 1.8], 3.0)}
        broken.subscribe([("mic", None, None)], self.send)
        self.assertEqual([e["text"] for e in self.wait_count(1, 15)], ["фраза"])

    def test_silent_mic_note(self):
        """Микрофон отдаёт ровные нули (macOS без разрешения): клиентам - предупреждение, один раз."""
        FakeCapture.signals = {"mic": np.zeros(int(4 * stt.RATE), dtype=np.float32)}
        with mock.patch.object(hub, "SILENT_MIC_S", 1.0), mock.patch("bormotograf.voice.playback.mic_muted", return_value=False):
            self.hub.subscribe([("mic", None, None)], self.send)
            events = self.wait_count(1, 10)
            self.assertEqual(len(events), 1, events)
            self.assertIn("ровную тишину", events[0]["note"])
            late = []  # подписавшийся позже тоже узнаёт
            self.hub.subscribe([("mic", None, None)], late.append)
            self.assertEqual(late, events)
            self.assertEqual(self.wait_events(), events)  # не повторяется

    def test_capture_note_reaches_clients(self):
        """Сообщение процесса захвата (сменился выход, вынут микрофон) доходит до клиентов (#247)."""
        FakeCapture.signals = {"mic": bursts([], 3.0)}
        self.hub.subscribe([("mic", None, None)], self.send)
        source = next(iter(self.hub.sources.values()))
        with open(source.path / "notes", "a", encoding="utf-8", newline="\n") as f:
            f.write("внимание: микрофон отключён\n")
        self.assertEqual(self.wait_count(1, 10), [{"note": "внимание: микрофон отключён"}])

    def test_quiet_live_mic_no_note(self):
        FakeCapture.signals = {"mic": bursts([], 2.5)}  # тишина, но живой микрофон шумит
        with mock.patch.object(hub, "SILENT_MIC_S", 1.0), mock.patch("bormotograf.voice.playback.mic_muted", return_value=False):
            self.hub.subscribe([("mic", None, None)], self.send)
            self.assertEqual(self.wait_events(), [])


if __name__ == "__main__":
    unittest.main()
