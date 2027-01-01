"""Подавитель эха и перебивание в разных комнатах - без звуковых устройств (tests/room.py).

Звучит "агент" (образец), микрофон слышит его эхо через модель комнаты: отзвук,
искажения и полосу динамика, расхождение часов, шум. Пользователь говорит поверх.
Проверяется обработка: WebRTC AEC3 (помощник, voice/echo.rs), решение о перебивании
(помощник, ear/barge.rs) и очистка дорожки микрофона записи (voice/recording).
"""

import tempfile
import time
import unittest

import numpy as np

from tests import journalwriter
from tests.canceller import cancelled, recording
from tests.earprocess import Ear
from tests.room import ROOMS, Room, band, convolve
from tests.signals import FRAME, level_db, voiced
from tests.signals import RATE as R

AGENT_S = 8.0
USER_AT = 4.0
STALL_AT = 1.75  # между словами агента
ECHO_ONLY = (2.0, 3.9)  # агент говорит, пользователь молчит; подавитель уже сошёлся
USER_SPAN = (4.1, 4.7)  # пользователь говорит поверх агента


def agent():
    return voiced(list(np.arange(0.0, AGENT_S - 0.5, 0.6)), AGENT_S, 120, seed=4)


def user(level=0.15):
    return voiced([USER_AT], AGENT_S, 210, level=level, seed=5)


def span(x, a_b):
    return x[int(a_b[0] * R):int(a_b[1] * R)]


def kept_db(out, near, a_b, max_lag_s=0.03):
    """Сколько голоса пользователя осталось после подавителя: проекция на него, дБ.
    Подавитель с фильтром низких частот сдвигает звук на 9-15 мс и меняет знак - проекция по
    лучшему сдвигу."""
    a, b = int(a_b[0] * R), int(a_b[1] * R)
    n = near[a:b].astype(np.float64)
    lag = int(max_lag_s * R)
    o = out[a - lag:b + lag].astype(np.float64)
    best = np.max(np.abs(np.correlate(o, n, "valid")))
    return 20 * np.log10(best / np.dot(n, n) + 1e-9)


def barge_in(raw, ref):
    """Когда разбор звука заметил бы перебивание, если агент звучит с начала raw. Время от начала или None."""
    return next(iter(heard(raw, ref)[0]), None)


def heard(raw, ref, starts=(0.0,)):
    """Что услышал бы разбор звука (native/bormotograf/src/ear), если агент произносит ref с моментов starts от
    начала raw: когда перебит ответ и когда начались фразы пользователя."""
    begin = time.time() - len(raw) / R
    barges, phrases = [], []

    def on_event(kind, value, _):
        if kind == "barge":
            barges.append(value - begin)
        elif kind == "phrase" and not value["echo"]:
            phrases.append(value["started"] - begin)

    with tempfile.TemporaryDirectory() as tmp:
        writer = journalwriter.Writer(tmp)
        for k in range(0, len(raw) - FRAME + 1, FRAME):
            writer.write(raw[k:k + FRAME], begin + (k + FRAME) / R)
        writer.close()
        ear = Ear(tmp, on_event)
        ear.state(None, True, False)
        for start in starts:
            ear.said(begin + start, ref)
        ear.listen()
        ear.finish()
    return barges, phrases


class RoomEchoTest(unittest.TestCase):
    def run_room(self, room, near=None):
        ref = agent()
        raw = room.mic(ref, near)
        return ref, raw

    def test_echo_removed(self):
        """Эхо срезано на 20 дБ, а в шуме - до уровня шума."""
        for name, room in ROOMS.items():
            with self.subTest(name):
                ref, raw = self.run_room(room)
                out = cancelled(raw, ref)
                echo, left = level_db(span(raw, ECHO_ONLY)), level_db(span(out, ECHO_ONLY))
                self.assertLess(left, max(echo - 20, room.noise_db + 6), f"эхо {echo:.1f}, осталось {left:.1f}")

    def test_user_kept_over_echo(self):
        """Пользователь громче эха: его голос почти не тронут.

        В гулкой комнате подавитель убирает 4.0 дБ, доли - от процессора: порог с запасом."""
        for name, room in ROOMS.items():
            if room.coupling > 0.3:
                continue  # эхо громче пользователя - test_loud_echo_user_barge_in
            with self.subTest(name):
                near = user()
                ref, raw = self.run_room(room, near)
                self.assertGreater(kept_db(cancelled(raw, ref), near, USER_SPAN), -4.5)

    def test_hiss_kept_over_echo(self):
        """Глухой согласный поверх агента остаётся: без "ст" короткое "стоп" распознаётся как "оп" (#293)."""
        count, at = int(0.15 * R), int(USER_AT * R)
        near = np.zeros(int(AGENT_S * R), np.float32)
        near[at:at + count] = np.random.default_rng(7).standard_normal(count) * np.hanning(count) * 0.04
        near = convolve(near, band(3500, 7500))
        for name, room in ROOMS.items():
            with self.subTest(name):
                ref, raw = self.run_room(room, near)
                self.assertGreater(kept_db(cancelled(raw, ref), near, (USER_AT, USER_AT + 0.15)), -5)

    def test_loud_echo_user_barge_in(self):
        """Эхо на 5 дБ громче пользователя (громкий динамик рядом): AEC3 при двойной речи глушит
        и его, на 10-20 дБ, но перебить голосом можно - остаток эха известен (#118)."""
        near = user()
        ref, raw = self.run_room(ROOMS["громкий динамик"], near)
        self.assertLess(kept_db(cancelled(raw, ref), near, USER_SPAN), -10)
        at = barge_in(raw, ref)
        self.assertIsNotNone(at)
        self.assertTrue(USER_AT < at < USER_AT + 1.0, at)

    def test_agent_alone_not_barge_in(self):
        """Один агент - не перебивание ни в одной комнате: ответ не обрывается своим голосом."""
        for name, room in ROOMS.items():
            with self.subTest(name):
                ref, raw = self.run_room(room)
                self.assertIsNone(barge_in(raw, ref))

    def test_user_barge_in(self):
        """Пользователь заговорил поверх агента: перебивание - в первую секунду его речи."""
        for name, room in ROOMS.items():
            with self.subTest(name):
                ref, raw = self.run_room(room, user())
                at = barge_in(raw, ref)
                self.assertIsNotNone(at)
                self.assertTrue(USER_AT < at < USER_AT + 1.0, at)

    def test_quiet_user_barge_in(self):
        """Тихий пользователь (на 10 дБ тише обычного) в обычной комнате - тоже перебивает."""
        ref, raw = self.run_room(ROOMS["комната с отзвуком"], user(level=0.05))
        self.assertIsNotNone(barge_in(raw, ref))

    def test_headphones_barge_in(self):
        """Наушники, эха нет: подавитель ещё не узнал путь эха и глушит пользователя, но
        перебить можно с начала ответа, а не через 6-7 с (#251)."""
        for noise_db in (-45, -70, -120):
            room = Room(coupling=0.0, noise_db=noise_db)
            for user_at in np.arange(1.5, 6.6, 0.5):
                with self.subTest(noise_db=noise_db, user_at=user_at):
                    near = voiced([user_at, user_at + 0.6], AGENT_S, 210, seed=5)
                    ref, raw = self.run_room(room, near)
                    at = barge_in(raw, ref)
                    self.assertIsNotNone(at)
                    self.assertTrue(user_at < at < user_at + 1.0, at)

    def test_headphones_agent_alone_not_barge_in(self):
        """Наушники, пользователь молчит: шум микрофона - не перебивание."""
        for coupling in (0.0, 0.001, 0.01, 0.03):
            for noise_db in (-45, -70, -120):
                with self.subTest(coupling=coupling, noise_db=noise_db):
                    ref, raw = self.run_room(Room(coupling=coupling, noise_db=noise_db, rt60_s=0.3))
                    self.assertIsNone(barge_in(raw, ref))

    def test_noise_not_barge_in(self):
        """Постоянный шум микрофона не обрывает ответ с паузами: подавитель глушит его и
        отпускает, и отпущенный шум был похож на речь (#252)."""
        ref = voiced(list(np.arange(0.0, AGENT_S - 0.5, 1.5)), AGENT_S, 120, seed=4)
        for noise_db in (-40, -45, -50):
            for coupling in (0.0, 0.15):
                with self.subTest(noise_db=noise_db, coupling=coupling):
                    raw = Room(coupling=coupling, noise_db=noise_db, rt60_s=0.3).mic(ref)
                    self.assertIsNone(barge_in(raw, ref))
                    raw = raw + user()
                    at = barge_in(raw, ref)
                    self.assertIsNotNone(at)
                    self.assertTrue(USER_AT < at < USER_AT + 1.0, at)


    def unlike(self):
        """Агент, у которого, как у живой речи, один слог не похож на другой: voiced - ровный тон."""
        noise = np.random.default_rng(8).standard_normal(int(AGENT_S * R)).astype(np.float32)
        smooth = np.convolve(np.abs(agent()), np.ones(FRAME) / FRAME, "same")
        return (agent() * 0.5 + 0.7 * noise * smooth).astype(np.float32)

    def late_echo(self, room, delay_s=0.0, stall_s=0.0, near=None):
        """Эхо, отставшее от образца: выход запаздывает на delay_s, а на STALL_AT звук запнулся на stall_s."""
        ref = self.unlike()
        echo, at = room.echo(ref), int(STALL_AT * R)
        gap = np.zeros(int(stall_s * R), dtype=np.float32)
        late = np.concatenate([np.zeros(int(delay_s * R), dtype=np.float32), echo[:at], gap, echo[at:]])[:len(ref)]
        raw = late + room.noise(len(ref))
        return ref, (raw if near is None else raw + near).astype(np.float32)

    def test_late_echo_not_barge_in(self):
        """Звук ответа запнулся или запаздывает: ответ не обрывается своим голосом (#278)."""
        cases = [(delay_s, 0.0) for delay_s in (0.3, 0.45, 0.8, 1.5)] + [(0.05, s) for s in (0.1, 0.2, 0.4, 0.8, 1.5)]
        for name in ("комната с отзвуком", "динамик ноутбука", "громкий динамик"):
            for delay_s, stall_s in cases:
                with self.subTest(name, delay_s=delay_s, stall_s=stall_s):
                    ref, raw = self.late_echo(ROOMS[name], delay_s, stall_s)
                    self.assertIsNone(barge_in(raw, ref))

    def test_next_answers_not_heard(self):
        """Отметка начала у каждого ответа дрожит на миллисекунды: подавитель не подстраивается к каждому
        заново, ответ не обрывается своим голосом, и его начало не приходит фразой пользователя (#290)."""
        ref, late_s = self.unlike(), (0.002, -0.005, 0.003, -0.02, 0.004, -0.002, 0.002)
        starts = [0.5 + k * (len(ref) / R + 1) for k in range(len(late_s))]
        for name in ("комната с отзвуком", "динамик ноутбука", "громкий динамик"):
            with self.subTest(name):
                echo = ROOMS[name].echo(ref)
                raw = ROOMS[name].noise(int((starts[-1] + len(ref) / R + 1) * R))
                for start, late in zip(starts, late_s, strict=True):
                    at = int((start + late) * R)
                    raw[at:at + len(echo)] += echo
                self.assertEqual(heard(raw.astype(np.float32), ref, starts), ([], []))

    def test_user_barge_in_after_stall(self):
        """Звук запнулся, а потом заговорил пользователь: его слышно."""
        for stall_s in (0.1, 0.4):
            with self.subTest(stall_s=stall_s):
                at = barge_in(*reversed(self.late_echo(ROOMS["динамик ноутбука"], 0.05, stall_s, user())))
                self.assertIsNotNone(at)
                self.assertTrue(USER_AT < at < USER_AT + 1.0, at)


class RecordingRoomTest(unittest.TestCase):
    """Дорожка микрофона записи bormo record: звук собеседников вычитается в любой комнате."""

    def test_cancel_echo(self):
        """Короткая запись: пользователь сказал одну фразу поверх собеседника."""
        out, near = agent(), user()
        for name, room in ROOMS.items():
            if room.coupling > 0.3:
                continue  # эхо громче пользователя - AEC3 глушит и его, test_loud_echo_user_barge_in
            with self.subTest(name):
                clean = recording(room.mic(out, near), out)
                raw = room.mic(out)
                self.assertLess(level_db(span(clean, ECHO_ONLY)), level_db(span(raw, ECHO_ONLY)) - 10)
                self.assertGreater(kept_db(clean, near, USER_SPAN), -6)

    def test_cancel_echo_double_talk(self):
        """Пользователь говорит поверх собеседника каждые 1.5 с: по громкости эхо не отличить
        от наушников, подавитель всё равно вычитает его (#122) и голос сохраняет с первой фразы."""
        total = 12.0
        out = voiced(list(np.arange(0.0, total - 0.5, 0.6)), total, 120, seed=4)
        starts = list(np.arange(0.5, total - 0.6, 1.5))
        near = voiced(starts, total, 210, level=0.15, seed=5)
        for name, room in ROOMS.items():
            if room.coupling > 0.3:
                continue
            with self.subTest(name):
                clean = recording(room.mic(out, near), out)
                raw = room.mic(out)
                for t in starts:
                    self.assertGreater(kept_db(clean, near, (t + 0.1, t + 0.55)), -6, t)
                    gap = (t + 0.7, t + 1.4)  # пользователь молчит
                    self.assertLess(level_db(span(clean, gap)), level_db(span(raw, gap)) - 10, t)

    def test_headphones(self):
        """Наушники: эха нет, голос пользователя не тронут с первой фразы."""
        out = agent()
        starts = [0.3, 1.8, 4.0]
        near = voiced(starts, AGENT_S, 210, level=0.15, seed=5)
        clean = recording(Room(coupling=0.0).mic(out, near), out)
        for t in starts:
            self.assertGreater(kept_db(clean, near, (t + 0.1, t + 0.55)), -4, t)


if __name__ == "__main__":
    unittest.main()
