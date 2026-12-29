"""Подавитель эха и перебивание в разных комнатах - без звуковых устройств (tests/room.py).

Звучит "агент" (образец), микрофон слышит его эхо через модель комнаты: отзвук,
искажения и полосу динамика, расхождение часов, шум. Пользователь говорит поверх.
Проверяется обработка: WebRTC AEC3 (echo.EchoCanceller), решение о перебивании
(echo.BargeIn) и очистка дорожки микрофона записи (echo.cancel_echo).
"""

import contextlib
import unittest
from types import SimpleNamespace

import numpy as np

from bormotograf.service import hub
from bormotograf.voice import echo, stt
from tests.room import ROOMS, Room
from tests.test_hub import voiced

R = stt.RATE
AGENT_S = 8.0
USER_AT = 4.0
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


def cancelled(raw, ref):
    """Микрофон после нового подавителя."""
    with contextlib.closing(echo.EchoCanceller()) as canceller:
        return canceller.process(raw, ref)


def barge_in(raw, after, ref):
    """Когда сработало бы перебивание: сам Source._watch_barge_in из hub (#163), агент звучит с 0 с.
    Время срабатывания или None."""
    fired = []
    said = SimpleNamespace(playing=lambda host, t: 0.0)
    source = SimpleNamespace(key=("mic", None, None, ()), reader=SimpleNamespace(time_of=lambda index: index / R),
                             hub=SimpleNamespace(said=said, interrupt=lambda host, t: fired.append(t)))
    seg = stt.Segmenter(lambda *_: None, clock=lambda: 0.0)
    barge = echo.BargeIn()
    for k in range(0, len(raw) - stt.FRAME + 1, stt.FRAME):
        frame = slice(k, k + stt.FRAME)
        seg.push(after[frame])
        hub.Source._watch_barge_in(source, barge, raw[frame], after[frame], seg, k + stt.FRAME, ref[frame])
        if fired:
            return fired[0]
    return None


class RoomEchoTest(unittest.TestCase):
    def run_room(self, room, near=None):
        ref = agent()
        raw = room.mic(ref, near)
        return ref, raw, cancelled(raw, ref)

    def test_echo_removed(self):
        """Эхо срезано на 20 дБ, а в шуме - до уровня шума."""
        for name, room in ROOMS.items():
            with self.subTest(name):
                _, raw, out = self.run_room(room)
                echo, left = stt.level_db(span(raw, ECHO_ONLY)), stt.level_db(span(out, ECHO_ONLY))
                self.assertLess(left, max(echo - 20, room.noise_db + 6), f"эхо {echo:.1f}, осталось {left:.1f}")

    def test_user_kept_over_echo(self):
        """Пользователь громче эха: его голос почти не тронут.

        В гулкой комнате подавитель убирает 4.0 дБ, доли - от процессора: порог с запасом."""
        for name, room in ROOMS.items():
            if room.coupling > 0.3:
                continue  # эхо громче пользователя - test_loud_echo_user_barge_in
            with self.subTest(name):
                near = user()
                _, _, out = self.run_room(room, near)
                self.assertGreater(kept_db(out, near, USER_SPAN), -4.5)

    def test_loud_echo_user_barge_in(self):
        """Эхо на 5 дБ громче пользователя (громкий динамик рядом): AEC3 при двойной речи глушит
        и его, на 10-20 дБ, но перебить голосом можно - остаток эха известен (#118)."""
        near = user()
        ref, raw, out = self.run_room(ROOMS["громкий динамик"], near)
        self.assertLess(kept_db(out, near, USER_SPAN), -10)
        at = barge_in(raw, out, ref)
        self.assertIsNotNone(at)
        self.assertTrue(USER_AT < at < USER_AT + 1.0, at)

    def test_agent_alone_not_barge_in(self):
        """Один агент - не перебивание ни в одной комнате: ответ не обрывается своим голосом."""
        for name, room in ROOMS.items():
            with self.subTest(name):
                ref, raw, out = self.run_room(room)
                self.assertIsNone(barge_in(raw, out, ref))

    def test_user_barge_in(self):
        """Пользователь заговорил поверх агента: перебивание - в первую секунду его речи."""
        for name, room in ROOMS.items():
            with self.subTest(name):
                ref, raw, out = self.run_room(room, user())
                at = barge_in(raw, out, ref)
                self.assertIsNotNone(at)
                self.assertTrue(USER_AT < at < USER_AT + 1.0, at)

    def test_quiet_user_barge_in(self):
        """Тихий пользователь (на 10 дБ тише обычного) в обычной комнате - тоже перебивает."""
        ref, raw, out = self.run_room(ROOMS["комната с отзвуком"], user(level=0.05))
        self.assertIsNotNone(barge_in(raw, out, ref))

    def test_headphones_barge_in(self):
        """Наушники, эха нет: подавитель ещё не узнал путь эха и глушит пользователя, но
        перебить можно с начала ответа, а не через 6-7 с (#251)."""
        for noise_db in (-45, -70, -120):
            room = Room(coupling=0.0, noise_db=noise_db)
            for user_at in np.arange(1.5, 6.6, 0.5):
                with self.subTest(noise_db=noise_db, user_at=user_at):
                    near = voiced([user_at, user_at + 0.6], AGENT_S, 210, seed=5)
                    ref, raw, out = self.run_room(room, near)
                    at = barge_in(raw, out, ref)
                    self.assertIsNotNone(at)
                    self.assertTrue(user_at < at < user_at + 1.0, at)

    def test_headphones_agent_alone_not_barge_in(self):
        """Наушники, пользователь молчит: шум микрофона - не перебивание."""
        for coupling in (0.0, 0.001, 0.01, 0.03):
            for noise_db in (-45, -70, -120):
                with self.subTest(coupling=coupling, noise_db=noise_db):
                    ref, raw, out = self.run_room(Room(coupling=coupling, noise_db=noise_db, rt60_s=0.3))
                    self.assertIsNone(barge_in(raw, out, ref))

    def test_noise_not_barge_in(self):
        """Постоянный шум микрофона не обрывает ответ с паузами: подавитель глушит его и
        отпускает, и отпущенный шум был похож на речь (#252)."""
        ref = voiced(list(np.arange(0.0, AGENT_S - 0.5, 1.5)), AGENT_S, 120, seed=4)
        for noise_db in (-40, -45, -50):
            for coupling in (0.0, 0.15):
                with self.subTest(noise_db=noise_db, coupling=coupling):
                    raw = Room(coupling=coupling, noise_db=noise_db, rt60_s=0.3).mic(ref)
                    self.assertIsNone(barge_in(raw, cancelled(raw, ref), ref))
                    raw = raw + user()
                    at = barge_in(raw, cancelled(raw, ref), ref)
                    self.assertIsNotNone(at)
                    self.assertTrue(USER_AT < at < USER_AT + 1.0, at)


class RecordingRoomTest(unittest.TestCase):
    """Дорожка микрофона записи bormo record: звук собеседников вычитается в любой комнате."""

    def test_cancel_echo(self):
        """Короткая запись: пользователь сказал одну фразу поверх собеседника."""
        from bormotograf.voice.echo import cancel_echo

        out, near = agent(), user()
        for name, room in ROOMS.items():
            if room.coupling > 0.3:
                continue  # эхо громче пользователя - AEC3 глушит и его, test_loud_echo_user_barge_in
            with self.subTest(name):
                clean = cancel_echo(room.mic(out, near), out)
                raw = room.mic(out)
                self.assertLess(stt.level_db(span(clean, ECHO_ONLY)), stt.level_db(span(raw, ECHO_ONLY)) - 10)
                self.assertGreater(kept_db(clean, near, USER_SPAN), -6)

    def test_cancel_echo_double_talk(self):
        """Пользователь говорит поверх собеседника каждые 1.5 с: по громкости эхо не отличить
        от наушников, подавитель всё равно вычитает его (#122) и голос сохраняет с первой фразы."""
        from bormotograf.voice.echo import cancel_echo

        total = 12.0
        out = voiced(list(np.arange(0.0, total - 0.5, 0.6)), total, 120, seed=4)
        starts = list(np.arange(0.5, total - 0.6, 1.5))
        near = voiced(starts, total, 210, level=0.15, seed=5)
        for name, room in ROOMS.items():
            if room.coupling > 0.3:
                continue
            with self.subTest(name):
                clean = cancel_echo(room.mic(out, near), out)
                raw = room.mic(out)
                for t in starts:
                    self.assertGreater(kept_db(clean, near, (t + 0.1, t + 0.55)), -6, t)
                    gap = (t + 0.7, t + 1.4)  # пользователь молчит
                    self.assertLess(stt.level_db(span(clean, gap)), stt.level_db(span(raw, gap)) - 10, t)

    def test_headphones(self):
        """Наушники: эха нет, голос пользователя не тронут с первой фразы."""
        from bormotograf.voice.echo import cancel_echo

        out = agent()
        starts = [0.3, 1.8, 4.0]
        near = voiced(starts, AGENT_S, 210, level=0.15, seed=5)
        clean = cancel_echo(Room(coupling=0.0).mic(out, near), out)
        for t in starts:
            self.assertGreater(kept_db(clean, near, (t + 0.1, t + 0.55)), -4, t)


if __name__ == "__main__":
    unittest.main()
