"""Отсев эха в записи по дорожкам: python -m unittest discover -s tests"""
import unittest

import numpy as np

from bormotograf.voice.echo import drop_echo

RATE = 16000


def bursts(seed, seconds=3.0):
    """Шум со слогами: громкость меняется каждые 0,15-0,4 с."""
    rng = np.random.default_rng(seed)
    out, n = [], int(seconds * RATE)
    while sum(map(len, out)) < n:
        out.append(rng.standard_normal(int(rng.uniform(0.15, 0.4) * RATE)) * rng.choice([0.01, 0.3]))
    return np.concatenate(out)[:n].astype(np.float32)


class EchoTest(unittest.TestCase):
    def setUp(self):
        self.out = bursts(1)
        self.theirs = [(0.0, 3.0, "Привет, занимался задачей")]

    def test_echo_with_other_words_is_dropped(self):
        lag = int(0.08 * RATE)
        mic = np.concatenate([np.zeros(lag, np.float32), self.out[:-lag]]) * 0.2
        self.assertEqual(drop_echo([(0.0, 3.0, "привет занимался за дачей")], self.theirs, mic, self.out), [])
        self.assertEqual(drop_echo([(0.0, 3.0, "при вед за ним")], self.theirs, mic, self.out), [])

    def test_own_reply_with_same_words_is_kept(self):
        mic = bursts(2)
        mine = [(0.0, 3.0, "Кирилл, привет")]
        self.assertEqual(drop_echo(mine, [(0.0, 3.0, "Привет")], mic, self.out), mine)

    def test_without_audio_words_decide(self):
        self.assertEqual(drop_echo([(0.0, 3.0, "Привет")], [(0.0, 3.0, "Привет")]), [])


class CancelEchoTest(unittest.TestCase):
    """Дорожка микрофона записи bormo record очищается от звука собеседников."""

    def test_echo_removed_user_kept(self):
        from bormotograf.voice import stt
        from bormotograf.voice.echo import cancel_echo
        from tests.test_hub import voiced

        out = voiced([0.5, 1.5, 2.5, 3.5, 4.5], 6.0, 120, seed=4)
        delay = int(0.05 * stt.RATE)
        mic = np.zeros_like(out)
        mic[delay:] = out[:-delay] * 0.3  # эхо из динамиков
        user = voiced([5.2], 6.0, 210, level=0.1, seed=5)
        clean = cancel_echo(mic + user, out)
        a, b = int(3.0 * stt.RATE), int(4.8 * stt.RATE)  # только эхо
        self.assertLess(stt.level_db(clean[a:b]), stt.level_db(mic[a:b]) - 10)
        c = int(5.3 * stt.RATE)  # пользователь
        self.assertGreater(stt.level_db(clean[c:c + 4000]), stt.level_db(user[c:c + 4000]) - 6)

    def test_headphones_user_kept(self):
        """Наушники: эха нет, подавитель после прогрева не трогает голос с первой фразы (#122)."""
        from bormotograf.voice import stt
        from bormotograf.voice.echo import cancel_echo
        from tests.test_hub import voiced

        out = voiced([0.5, 1.5, 2.5], 4.0, 120, seed=4)
        mic = voiced([0.3, 2.0], 4.0, 210, level=0.1, seed=5)  # эха нет
        clean = cancel_echo(mic, out)
        for t in (0.3, 2.0):
            a, b = int((t + 0.05) * stt.RATE), int((t + 0.5) * stt.RATE)
            self.assertGreater(stt.level_db(clean[a:b]), stt.level_db(mic[a:b]) - 4, t)

    def test_long_record(self):
        """Запись идёт помощнику кусками: длина любая, и на стыках кусков эхо вычитается."""
        from bormotograf.voice import echo, stt

        n = 2 * echo.AEC_BLOCK + 77
        out = np.random.default_rng(1).normal(0, 0.1, n).astype(np.float32)
        delay = int(0.05 * stt.RATE)
        mic = np.zeros_like(out)
        mic[delay:] = out[:-delay] * 0.3
        clean = echo.cancel_echo(mic, out)
        self.assertEqual(len(clean), n)
        joint = slice(echo.AEC_BLOCK - 1600, echo.AEC_BLOCK + 1600)
        self.assertLess(stt.level_db(clean[joint]), stt.level_db(mic[joint]) - 20)

    def test_silent_out_unchanged(self):
        from bormotograf.voice.echo import cancel_echo
        from tests.test_hub import voiced

        mic = voiced([0.8, 2.0], 3.0, 210, seed=5)
        self.assertIs(cancel_echo(mic, np.zeros_like(mic)), mic)


if __name__ == "__main__":
    unittest.main()
