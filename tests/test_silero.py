"""Голос Silero в своём процессе (#235): настоящий процесс и обмен, torch подменён."""

import os
import random
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from fakeprograms import Machine
from hubserver import HubServer, ask, catalog, hub, web

from bormotograf.core import helper
from bormotograf.voice import silero
from tests.answering import Voice

SILERO = [sys.executable, "-P", "-m", silero.__name__]
# голос "говорит" по 480 отсчётов на букву; print - как у настоящих torch и ruaccent, которые пишут в stdout
TORCH = """
import os
import numpy as np

def set_num_threads(count):
    print("torch: потоков", count)

def device(name):
    return name

class Sound(np.ndarray):
    def numpy(self):
        return np.asarray(self)

class Model:
    def to(self, where):
        print("torch: модель на", where)

    def apply_tts(self, text, speaker, sample_rate):
        print("torch: читаю", text)
        if "ошибка" in text:
            raise ValueError("не прочитать\\nв две строки")
        if "сбой" in text:
            os._exit(3)
        level = {"xenia": 0.1, "baya": 0.2}[speaker]
        return np.full(480 * len(text), level, dtype=np.float32).view(Sound)

class package:
    class PackageImporter:
        def __init__(self, path):
            assert open(path).read() == "модель"

        def load_pickle(self, package, name):
            return Model()
"""
SILENCE = int(silero.RATE * (silero.LEAD_S + silero.PAUSE_S))


class ProcessTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "torch.py").write_text(textwrap.dedent(TORCH), encoding="utf-8")
        (root / "ruaccent.py").write_text("raise ImportError('в тесте без ударений')", encoding="utf-8")
        self.model = root / "silero.pt"
        self.model.write_text("модель", encoding="utf-8")
        paths = os.pathsep.join([str(root), *filter(None, [os.environ.get("PYTHONPATH")])])
        patcher = mock.patch.dict(os.environ, PYTHONPATH=paths, PYTHONUTF8="1")
        patcher.start()
        self.addCleanup(patcher.stop)

    def voice(self, name="xenia"):
        voice = Voice([*SILERO, "--model", str(self.model), "--voice", name])
        self.addCleanup(voice.engine.close)
        return voice

    def test_failure_told_in_utf8(self):
        """Причину сбоя помощник читает в UTF-8, какой бы ни была кодировка консоли."""
        line = [*SILERO, "--model", "нет-модели.pt", "--voice", "xenia"]
        with mock.patch.dict(os.environ, PYTHONIOENCODING="cp1251"):
            done = subprocess.run(line, stdin=subprocess.DEVNULL, capture_output=True, check=False)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("нет-модели.pt", done.stderr.decode("utf-8"))

    def test_reads_aloud(self):
        voice = self.voice()
        self.assertEqual(voice.rate, silero.RATE)
        sound = voice("Привет, мир.")
        self.assertEqual(len(sound), SILENCE + 480 * len("Привет, мир."))
        self.assertAlmostEqual(float(sound.max()), 0.1, places=3)
        self.assertFalse(sound[:int(silero.RATE * silero.LEAD_S)].any())
        self.assertEqual(len(voice("Да.", speed=2.0)), SILENCE + 480 * 3)  # скорость - только у Piper

    def test_voice_name(self):
        self.assertAlmostEqual(float(self.voice("baya")("Да.").max()), 0.2, places=3)

    def test_text_in_words(self):
        """Текст для голоса готовит сам процесс, как у Piper в помощнике."""
        self.assertEqual(len(self.voice()("5")), SILENCE + 480 * len("пять"))

    def test_error_of_one_phrase(self):
        voice = self.voice()
        with self.assertRaises(SystemExit) as stop:
            voice("ошибка")
        self.assertEqual(str(stop.exception), "синтез: ValueError: не прочитать в две строки")
        self.assertGreater(len(voice("Да.")), SILENCE)

    def test_crash_does_not_reach_owner(self):
        """Сбой torch роняет свой процесс, а не фоновый; следующая фраза запускает его заново."""
        voice = self.voice()
        with self.assertRaises(SystemExit):
            voice("сбой")
        self.assertGreater(len(voice("Да.")), SILENCE)

    def test_long_text_in_pieces(self):
        text = " ".join(["Слово за словом."] * 100)
        sound = self.voice()(text)
        pauses = len(silero.chunks(text))
        self.assertGreater(pauses, 1)
        self.assertGreater(len(sound), int(silero.RATE * silero.PAUSE_S) * pauses)


@unittest.skipUnless(helper.path(), "нет помощника bormotograf")
class PrepareTest(unittest.TestCase):
    """Команда помощника `silero`: пакеты и модели, без которых голоса нет; uv подменён."""

    REQUIRES = ("numpy", 'torch; extra == "silero"', "ruaccent<3,>=2.0.0; extra == 'silero'")

    def setUp(self):
        self.machine = Machine(self)
        self.packages = self.machine.home.parent / "packages"
        info = self.packages / "bormotograf-1.0.0.dist-info"
        info.mkdir(parents=True)
        requires = "".join(f"Requires-Dist: {package}\n" for package in self.REQUIRES)
        (info / "METADATA").write_text(f"Name: bormotograf\n{requires}", encoding="utf-8")
        (self.packages / "torch").mkdir()  # от прежней версии

    def prepare(self):
        """Ответ команды и её stderr; модель Silero на сервере есть, модели ударений нет."""
        with HubServer({"silero.pt": b"model"}) as server:
            env = {**self.machine.env, "HF_HUB_CACHE": str(self.machine.home / "hf"),
                   **catalog(self.machine.home / "catalog.json", silero=web(server.url, "silero.pt", b"model"),
                             stress=hub(["model.onnx"], "stress"))}
            with mock.patch.dict(os.environ, env):
                return ask("silero", "python", self.packages)

    def test_missing_package_installed(self):
        self.machine.add("uv")
        answer, _ = self.prepare()
        self.assertIn("не удалось поставить пакеты Silero", answer["failed"])  # uv не поставил ничего
        self.assertEqual([call for call in self.machine.calls("uv") if call[0] == "pip"],
                         [["pip", "install", "--python", "python", "ruaccent<3,>=2.0.0", "--index",
                           "https://download.pytorch.org/whl/cpu", "--index-strategy", "unsafe-best-match"]])

    def test_without_uv(self):
        answer, _ = self.prepare()
        self.assertIn("python -m pip install ruaccent", answer["failed"])

    def test_no_stress_model_is_told(self):
        """Всё стоит: uv не нужен; без модели ударений Silero работает, но об этом сказано."""
        (self.packages / "ruaccent.py").touch()
        answer, errors = self.prepare()
        self.assertEqual(Path(answer["model"]).read_bytes(), b"model")
        self.assertIn("ставит ударения сам", errors)


class ChunksTest(unittest.TestCase):
    def test_sentences_joined_up_to_limit(self):
        self.assertEqual(silero.chunks("Раз. Два! Три?", limit=9), ["Раз. Два!", "Три?"])
        self.assertEqual(silero.chunks("  "), [])

    def test_long_sentence_split(self):
        """Перечисление длиннее предела - кусками по запятым, а не одним куском (#163)."""
        text = ", ".join(f"пункт {i}" for i in range(400)) + "."
        parts = silero.chunks(text)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(p) <= 600 for p in parts), [len(p) for p in parts])
        self.assertEqual(" ".join(parts), text)
        words = " ".join(["слово"] * 300)  # без запятых - по словам
        self.assertTrue(all(len(p) <= 600 for p in silero.chunks(words)))
        mixed = "Да, " + words + "."  # одна запятая, а за ней длинный кусок - тоже по словам
        self.assertTrue(all(len(p) <= 600 for p in silero.chunks(mixed)), [len(p) for p in silero.chunks(mixed)])
        self.assertEqual(" ".join(silero.chunks(mixed)), mixed)

    def test_limit_counts_joining_space(self):

        rng = random.Random(1)
        for _ in range(300):
            text = " ".join("".join("а" for _ in range(rng.randint(1, 9))) + rng.choice([".", ",", ""])
                            for _ in range(rng.randint(1, 60)))
            for limit in (20, 50):
                parts = silero.chunks(text, limit=limit)
                self.assertTrue(all(len(p) <= limit for p in parts), (text, limit, parts))
                self.assertEqual(" ".join(parts), " ".join(text.split()))


if __name__ == "__main__":
    unittest.main()
