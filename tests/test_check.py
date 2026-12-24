"""Проверка звука (#169): эхо, ответ пользователя и советы - на подменных устройствах и распознавании."""

import io
import time
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest import mock

import numpy as np

from bormotograf.commands import check
from bormotograf.voice import stt


class EnvelopeTest(unittest.TestCase):
    def test_correlation_with_delay(self):
        rng = np.random.default_rng(0)
        played = rng.normal(-40, 10, 100)
        heard = np.concatenate([np.full(5, -60.0), played[:95] - 20])  # тише и на 5 кадров позже
        self.assertGreater(check.correlation(played, heard), 0.9)
        self.assertLess(check.correlation(played, rng.normal(-60, 1, 100)), 0.5)


class AdviceTest(unittest.TestCase):
    def test_tips(self):
        self.assertIn("выключен", check.advice({"zeros": True})[0])
        self.assertIn("не слышно", check.advice({"reply": None})[0])
        self.assertIn("тихо", check.advice({"reply": "раз", "level": -55.0})[0])
        self.assertIn("перегружен", check.advice({"reply": "раз", "level": -3.0})[0])
        self.assertIn("--interrupt", " ".join(check.advice({"reply": "раз", "level": -30.0, "echo": True})))
        self.assertIn("в порядке", check.advice({"reply": "раз", "level": -30.0})[0])


class RunTest(unittest.TestCase):
    """Вся проверка: тишина, фраза (микрофон слышит её тише), ответ пользователя."""

    def run_check(self, echo):
        state = {"playing": False, "after": None}
        rng = np.random.default_rng(1)
        phrase = (np.sin(np.arange(stt.RATE * 2) / 5) * 0.3).astype(np.float32)

        def frames(device, stop):
            i = 0
            while not stop.is_set():
                time.sleep(stt.FRAME / stt.RATE)
                frame = rng.normal(0, 0.0005, stt.FRAME).astype(np.float32)
                if state["playing"] and echo:  # без наушников микрофон слышит фразу тише
                    frame += np.resize(phrase[(i * stt.FRAME) % len(phrase):], stt.FRAME) * 0.1
                after = state["after"]
                if after is not None and 0.3 < time.time() - after < 1.3:  # пользователь отвечает
                    frame += rng.normal(0, 0.05, stt.FRAME).astype(np.float32)
                i += 1
                yield frame

        def play(samples, rate, spec=None):
            state["playing"] = True
            time.sleep(len(samples) / rate)
            state["playing"] = False
            state["after"] = time.time() + check.TAIL_S

        calls = []

        def recognize(samples):
            calls.append(len(samples))
            # в наушниках начало ответа могло попасть в окно фразы: его слова - не эхо
            return ("проверка звука скажите" if echo else "раз два") if len(calls) == 1 else "Раз, два, три."

        synth = mock.Mock(return_value=phrase, rate=stt.RATE)
        out = io.StringIO()
        with mock.patch.object(check.audio, "speaker", return_value=SimpleNamespace(name="Динамики")), \
                mock.patch.object(check.audio, "microphone", return_value=SimpleNamespace(name="Гарнитура")), \
                mock.patch.object(check.audio, "frames", side_effect=frames), \
                mock.patch.object(check.audio, "play", side_effect=play), \
                mock.patch("bormotograf.voice.tts.engine", return_value=synth), \
                mock.patch("bormotograf.client.server.RemoteRecognizer", return_value=recognize), \
                mock.patch.object(check, "NOISE_S", 0.3), redirect_stdout(out):
            self.assertEqual(check.run(listen_s=2.0), 0)
        return out.getvalue()

    def test_echo_and_reply(self):
        text = self.run_check(echo=True)
        self.assertIn("микрофон: Гарнитура", text)
        self.assertIn("эхо: микрофон слышит динамики", text)
        self.assertIn('ответ: "Раз, два, три."', text)
        self.assertIn("фразу услышали", text)
        self.assertIn("--interrupt", text)

    def test_headphones(self):
        text = self.run_check(echo=False)
        self.assertIn("эхо: нет", text)
        self.assertIn("звук в порядке", text)


if __name__ == "__main__":
    unittest.main()
