"""Микрофон выключен на время подсказки (say --mute-mic) и возвращён после сбоя: подменённые устройства."""

import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import fakedevices
import numpy as np

from bormotograf.commands import stopall
from bormotograf.core import helper
from bormotograf.system import audio, native
from bormotograf.voice import playback
from tests.supervised import Supervised

SILENCE = np.zeros(3200, np.float32)  # 0.2 с
SUPPORTED = fakedevices.supported([native.path()] if native.path() else [])


class Microphone(unittest.TestCase):
    """Гарнитура и веб-камера; каталог bormo - свой."""

    def setUp(self):
        self.fake = fakedevices.FakeDevices([("headset", "Гарнитура")],
                                            [("mic", "Микрофон гарнитуры"), ("cam", "Веб-камера")]).write()
        self.addCleanup(self.fake.cleanup)
        self.home = self.fake.path / "home"
        self.home.mkdir()
        patcher = mock.patch.dict(os.environ, {**self.fake.env, "XDG_CONFIG_HOME": self.fake.path.as_posix(),
                                               "BORMO_MODELS": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("BORMO_MIC", "BORMO_SPEAKER"):
            os.environ.pop(name, None)
        self.fake.control("mic", muted=False)
        self.notes = []

    def muted(self, mic="mic"):
        return self.fake.controls(mic)["muted"]

    def done(self, mic="mic"):
        return self.fake.controls(mic)["done"]

    def marks(self):
        return sorted(path.name.split("-")[0] for path in (self.home / "muted").glob("*.json"))

    def say(self, **options):
        return audio.play(SILENCE, 16000, mute_mic=True, on_note=self.notes.append, **options)


@unittest.skipUnless(SUPPORTED, "нет помощника с подменёнными устройствами")
class MuteTest(Microphone):
    def test_muted_during_phrase_and_restored(self):
        during = []
        self.say(on_start=lambda t: during.append((self.muted(), self.marks(), playback.mic_muted())))
        self.assertEqual(during, [(True, ["mute"], True)])
        self.assertEqual(self.done(), ["muted", "mute", "unmute"])
        self.assertEqual((self.marks(), playback.mic_muted(), self.notes), ([], False, []))

    def test_chosen_microphone(self):
        self.fake.control("cam", muted=False)
        self.say(mic="веб")
        self.assertEqual(self.done("cam"), ["muted", "mute", "unmute"])
        self.assertNotIn("done", self.fake.controls("mic"))  # не трогали

    def test_user_muted_stays_muted(self):
        self.fake.control("mic", muted=True)
        self.say()
        self.assertTrue(self.muted())
        self.assertEqual((self.done(), self.notes), (["muted"], []))

    def test_failed_mute_leaves_no_mark_and_reports(self):
        """Выключить не удалось: отметки "вернуть" не остаётся - позже она включила бы микрофон,
        который пользователь выключил сам, - фраза звучит, а причина - в ответе say."""
        self.fake.control("mic", muted=False, fail=["mute"])
        self.assertFalse(self.say())
        self.assertIn("фраза звучит с включённым", self.notes[0])
        self.assertIn("mute не вышло", self.notes[0])
        self.assertEqual((self.muted(), self.marks()), (False, []))
        self.assertGreater(len(self.fake.played("headset")), 0)

    def test_unreadable_state_leaves_mic_alone(self):
        """Состояние микрофона не узнать: не трогать вслепую и сказать об этом."""
        self.fake.control("mic", muted=False, fail=["muted"])
        self.say()
        self.assertIn("не трогаю", self.notes[0])
        self.assertEqual((self.done(), self.marks()), ([], []))

    def test_unmute_retried(self):
        """Разовый сбой включения после фразы - повтор, микрофон не остаётся выключенным."""
        self.fake.control("mic", muted=False, fail=["unmute"])
        self.say()
        self.assertEqual((self.muted(), self.notes, self.marks()), (False, [], []))

    def test_not_unmuted_is_reported_and_marked(self):
        self.fake.control("mic", muted=False, fail=["unmute"] * 3)
        self.say()
        self.assertIn("остался выключенным", self.notes[0])
        self.assertEqual((self.muted(), self.marks()), (True, ["mute"]))
        self.assertEqual(helper.ask("input", "restore", timeout=20), {"restored": 1})
        self.assertEqual((self.muted(), self.marks()), (False, []))

    def test_interrupted_answer_unmutes(self):
        stop = threading.Event()
        self.assertTrue(audio.play(np.zeros(16000 * 20, np.float32), 16000, mute_mic=True, stop=stop,
                                   on_start=lambda t: stop.set()))
        self.assertFalse(self.muted())


@unittest.skipUnless(SUPPORTED, "нет помощника с подменёнными устройствами")
class CrashTest(Microphone):
    """bormo или помощник пропали посреди фразы."""

    def start(self, **options):
        """Помощник играет длинную фразу с выключенным микрофоном."""
        samples = 16000 * 20
        process = subprocess.Popen([str(native.path()), "answer", "--rate", "16000", "--samples", str(samples),
                                    "--mute-mic"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, **options)
        self.addCleanup(process.wait)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.kill)
        process.stdin.write(bytes(samples * 4))
        process.stdin.flush()
        self.assertIn(b"start", process.stdout.readline())
        self.assertTrue(self.muted())
        return process

    def test_owner_gone(self):
        """Рабочий процесс упал: помощник видит закрытый stdin, смолкает и включает микрофон сам."""
        process = self.start()
        process.stdin.close()
        process.wait(10)
        self.assertEqual((self.muted(), self.marks()), (False, []))

    @unittest.skipIf(sys.platform == "win32", "Ctrl+C одному процессу в Windows не послать")
    def test_interrupt_from_terminal(self):
        """Ctrl+C терминал шлёт и помощнику: он не бросает микрофон выключенным."""
        process = self.start(start_new_session=True)
        os.killpg(process.pid, signal.SIGINT)
        time.sleep(0.3)
        self.assertIsNone(process.poll())
        process.stdin.close()
        process.wait(10)
        self.assertFalse(self.muted())

    def kill_helper(self):
        process = self.start()
        process.kill()
        process.stdin.close()
        process.wait(10)
        self.assertEqual((self.muted(), self.marks()), (True, ["mute"]))

    def test_supervisor_unmutes_after_helper(self):
        """Помощника сняли, рабочий процесс жив: микрофон включает сторож, не дожидаясь перезапуска."""
        self.kill_helper()
        sup = Supervised(self)
        os.rename(self.home / "muted", sup.home / "muted")
        sup.start("import sys; sys.stdin.read()")
        deadline = time.time() + 10
        while "возвращено микрофонов" not in sup.log() and time.time() < deadline:
            time.sleep(0.05)
        self.assertFalse(self.muted())
        self.assertIsNone(sup.proc.poll())

    def test_stop_unmutes(self):
        self.kill_helper()
        with mock.patch("sys.stderr"):
            stopall._restore_microphones()
        self.assertEqual((self.muted(), self.marks()), (False, []))


@unittest.skipUnless(SUPPORTED and sys.platform != "win32", "подменный ssh - скрипт sh")
class SshMuteTest(Microphone):
    """--ssh: микрофон той машины; подменный ssh выполняет команду здесь."""

    def setUp(self):
        super().setUp()
        self.log = self.fake.path / "log"
        ssh = self.fake.path / "ssh"
        ssh.write_text(f'#!/bin/sh\nfor last; do :; done\necho "$last" >> "{self.log}"\nexec sh -c "$last"\n')
        ssh.chmod(ssh.stat().st_mode | stat.S_IEXEC)
        for patcher in (mock.patch.dict(os.environ, {"PATH": f"{self.fake.path}{os.pathsep}{os.environ['PATH']}"}),
                        mock.patch("bormotograf.system.remote.helper", return_value=str(native.path()))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_default_input_there(self):
        self.say(host="laptop", mic="Веб-камера")  # --mic - вход этой машины, там - по умолчанию
        self.assertEqual((self.done(), self.notes, self.marks()), (["muted", "mute", "unmute"], [], []))
        log = self.log.read_text(encoding="utf-8")
        self.assertEqual(log.count(" input "), 3)
        self.assertIn("XDG_RUNTIME_DIR", log)

    def test_unreachable(self):
        ssh = self.fake.path / "ssh"
        ssh.write_text('#!/bin/sh\necho "ssh: No route to host" >&2\nexit 255\n')
        with self.assertRaises(SystemExit):
            self.say(host="laptop")
        self.assertIn("--ssh laptop: ssh: No route to host", self.notes[0])


@unittest.skipUnless(SUPPORTED, "нет помощника с подменёнными устройствами")
class OldMarksTest(Microphone):
    """Отметки прежней версии bormo (muted.json): из них уходит только то, что вернулось."""

    def test_returned_by_new_version(self):
        old = {"local:mic": [sys.executable, "-P", "-m", "bormotograf.system.sysmute", "unmute", "mic"],
               "volume:local:mic": [sys.executable, "-P", "-m", "bormotograf.system.sysmute", "volume", "mic", "0.4"],
               "laptop:@DEFAULT_SOURCE@": [sys.executable, "-c", "import sys; sys.exit('нет связи')"],
               "local:gone": ["/nonexistent/pactl", "set-source-mute", "gone", "0"]}
        self.fake.control("mic", muted=True, volume=0.9)
        sup = Supervised(self)
        (sup.home / "muted.json").write_text(json.dumps(old), encoding="utf-8")
        sup.start("pass")
        self.assertEqual(sup.wait(), 0, sup.log())
        state = self.fake.controls("mic")
        self.assertEqual((state["muted"], state["volume"]), (False, 0.4))
        self.assertFalse((sup.home / "muted.json").exists())
        self.assertEqual(len(list((sup.home / "muted").glob("mute-*.json"))), 2)  # ноутбук выключен, нет pactl
        self.assertIn("вернуть микрофон (laptop:@DEFAULT_SOURCE@)", sup.log())


class FallbackSayTest(unittest.TestCase):
    def test_say_returns_problem(self):
        """talk.say без фонового процесса отдаёт причину, по которой микрофон не выключился (#141)."""
        from bormotograf.commands import talk

        def play(samples, rate, speaker, host, mute_mic, mic, on_note):
            if mute_mic:
                on_note(f"не выключить {mic}")

        synth = mock.Mock(rate=22050, return_value=[0.0])
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": tmp, "BORMO_MODELS": tmp}), \
                mock.patch.object(talk.tts, "engine", return_value=synth), \
                mock.patch.object(talk.playback, "play_marked", play):
            self.assertEqual(talk.say("текст", mute_mic=True, mic="cam"), "не выключить cam")
            self.assertIsNone(talk.say("текст"))
            self.assertEqual(list(Path(tmp, "playing").glob("queue.*")), [])


if __name__ == "__main__":
    unittest.main()
