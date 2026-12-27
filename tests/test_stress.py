"""Ударения для Silero (#240): RUAccent и пакеты Silero. python -m unittest discover -s tests"""
import importlib.util
import sys
import unittest
from unittest import mock

from bormotograf.system import uvtool
from bormotograf.voice import stress
from bormotograf.voice.tts import engine_text

SILERO_REQUIRES = ["numpy", 'torch; extra == "silero"', "ruaccent<3,>=2.0.0; extra == 'silero'",
                   'pytest; extra == "test"']


class FakeRuaccent:
    """process_all RUAccent: плюс перед первой гласной слова без плюса."""

    def process_all(self, text):
        return " ".join(w if "+" in w else w.replace("а", "+а", 1) for w in text.split(" "))


class AccentorTest(unittest.TestCase):
    def test_without_package_text_unchanged(self):
        with mock.patch.dict(sys.modules, {"ruaccent": None}):
            accentor = stress.Accentor()
        self.assertFalse(accentor.ready)
        self.assertEqual(accentor("замок"), "замок")

    def test_without_model_text_unchanged(self):
        with mock.patch("bormotograf.core.models.stress", return_value=None) as model, \
                mock.patch.dict(sys.modules, {"ruaccent": mock.MagicMock()}):
            accentor = stress.Accentor(download=False)
        model.assert_called_once_with(False)
        self.assertEqual(accentor("замок"), "замок")

    def test_marks_text_for_silero(self):
        with mock.patch.object(stress, "_load", return_value=FakeRuaccent()):
            accentor = stress.Accentor()
        self.assertTrue(accentor.ready)
        self.assertEqual(engine_text("silero", "замок и втор+ой", accentor), "з+амок и втор+ой")
        self.assertEqual(engine_text("silero", "за\u0301мок", accentor), "з+амок")
        self.assertEqual(engine_text("piper", "замок и втор+ой", accentor), "замок и второй")

    @unittest.skipUnless(importlib.util.find_spec("ruaccent"), "нет пакета ruaccent (bormotograf[silero])")
    def test_ruaccent_homographs(self):
        """Настоящий RUAccent с моделью из кэша: омографы по смыслу фразы."""
        from bormotograf.core import models

        if models.stress(download=False) is None:
            self.skipTest("модель ударений не скачана: bormo setup --silero")
        accentor = stress.Accentor(download=False)
        self.assertIn("з+амок", accentor("Старинный замок на холме."))
        self.assertIn("зам+ок", accentor("Дверной замок сломался."))
        self.assertIn("втор+ой", accentor("Это второй вариант."))
        self.assertIn("зам+ок", accentor("Это з+амок, нет, зам+ок."))
        self.assertIn("Хл+опок - +это ткань", accentor("Хлопок - это ткань, а громкий хлопок напугал кота."))


class SileroPackagesTest(unittest.TestCase):
    def test_requirements_from_extra(self):
        with mock.patch("importlib.metadata.requires", return_value=SILERO_REQUIRES):
            self.assertEqual(uvtool.silero_requirements(), ["torch", "ruaccent<3,>=2.0.0"])

    def test_only_missing_installed(self):
        """torch от прежней версии на месте - ставится только ruaccent."""
        installed = {"torch"}
        with mock.patch("importlib.metadata.requires", return_value=SILERO_REQUIRES), \
                mock.patch("importlib.util.find_spec", side_effect=lambda name: name in installed or None), \
                mock.patch.object(uvtool, "find_uv", return_value="/bin/uv"), \
                mock.patch.object(uvtool, "uv_env", return_value={}), \
                mock.patch("subprocess.run") as run:
            run.return_value.returncode = 0
            run.side_effect = lambda *a, **k: installed.add("ruaccent") or run.return_value
            uvtool.ensure_silero()
        command = run.call_args.args[0]
        self.assertEqual(command[:6], ["/bin/uv", "pip", "install", "--python", sys.executable, "ruaccent<3,>=2.0.0"])
        self.assertEqual(command[6:], uvtool.torch_args())

    def test_nothing_missing_nothing_run(self):
        with mock.patch.object(uvtool, "missing_silero", return_value=[]), mock.patch("subprocess.run") as run:
            uvtool.ensure_silero()
        run.assert_not_called()

    def test_failed_install_reported(self):
        with mock.patch.object(uvtool, "missing_silero", return_value=["ruaccent"]), \
                mock.patch.object(uvtool, "find_uv", return_value="/bin/uv"), \
                mock.patch.object(uvtool, "uv_env", return_value={}), \
                mock.patch("subprocess.run") as run:
            run.return_value.returncode = 1
            with self.assertRaisesRegex(SystemExit, "не удалось поставить пакеты Silero"):
                uvtool.ensure_silero()


if __name__ == "__main__":
    unittest.main()
