"""Микрофон выключен на время подсказки: подменный pactl, возврат после сбоя."""

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bormotograf import models, mute, supervisor

PACTL = """#!/bin/sh
# подменный pactl: состояние микрофона в файле; ответ, как у настоящего, переведён по локали
state="$(dirname "$0")/state"
if [ "$LC_ALL" = C ]; then yes=yes; no=no; else yes=ja; no=nein; fi
case "$1" in
  get-source-mute) if [ "$(cat "$state" 2>/dev/null)" = 1 ]; then echo "Mute: $yes"; else echo "Mute: $no"; fi ;;
  set-source-mute) echo "$3" > "$state"; echo "$3" >> "$(dirname "$0")/history" ;;
esac
"""


@unittest.skipUnless(sys.platform.startswith("linux"), "подменный pactl - скрипт sh")
class MuteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        bin_dir = Path(self.tmp.name)
        pactl = bin_dir / "pactl"
        pactl.write_text(PACTL, encoding="utf-8")
        pactl.chmod(pactl.stat().st_mode | stat.S_IEXEC)
        self.state, self.history = bin_dir / "state", bin_dir / "history"
        for patcher in (mock.patch.dict(os.environ, {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                                                     "BORMO_MODELS": str(bin_dir / "home")}),
                        mock.patch.object(mute, "target", return_value=([], "headset")),
                        mock.patch.object(mute, "TAIL_S", 0),
                        mock.patch.object(mute, "supported", return_value=True)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def muted(self):
        return self.state.exists() and self.state.read_text().strip() == "1"

    def test_muted_during_phrase_and_restored(self):
        told = []
        with mute.Muted(notify=lambda key, command: told.append(command is not None)):
            self.assertTrue(self.muted())
            self.assertTrue((models.home() / "muted.json").exists())  # отметка - до выключения
        self.assertFalse(self.muted())
        self.assertFalse((models.home() / "muted.json").exists())
        self.assertEqual(told, [True, False])  # сторожу: выключила, вернула

    def test_user_muted_stays_muted(self):
        self.state.write_text("1")
        with mute.Muted():
            pass
        self.assertTrue(self.muted())
        self.assertFalse(self.history.exists())  # не трогали

    def test_user_muted_stays_muted_in_translated_locale(self):
        """pactl переводит ответ ("Mute: да"): выключенный пользователем микрофон не включается после фразы."""
        self.state.write_text("1")
        with mock.patch.dict(os.environ, {"LC_ALL": "ru_RU.UTF-8", "LANG": "ru_RU.UTF-8"}):
            with mute.Muted():
                pass
        self.assertTrue(self.muted())
        self.assertFalse(self.history.exists())
        self.assertIn("LC_ALL=C ", mute._pactl(["ssh", "host"], "get-source-mute", "@DEFAULT_SOURCE@")[-1])  # и по ssh

    def test_failed_mute_leaves_no_mark_and_reports(self):
        """Выключить не удалось: отметки "вернуть" не остаётся, а причина доступна для ответа say."""
        told = []
        with mock.patch.object(mute, "set_muted", side_effect=OSError("нет связи")):
            with mute.Muted(notify=lambda key, command: told.append(command is not None)) as muted:
                self.assertFalse(muted.active)
        self.assertIn("нет связи", muted.problem)
        self.assertFalse((models.home() / "muted.json").exists())  # иначе позже включили бы чужой выключатель
        self.assertEqual(told, [True, False])
        self.assertEqual(mute.restore_all(), 0)

    def test_unreadable_state_leaves_mic_alone(self):
        """pactl или ssh упал при чтении состояния: микрофон не трогать вслепую и сказать об этом."""
        with mock.patch.dict(os.environ, {"PATH": "/nonexistent"}):  # pactl не найден
            with mute.Muted() as muted:
                self.assertFalse(muted.active)
        self.assertIn("не трогаю", muted.problem)
        self.assertFalse(self.history.exists())
        self.assertFalse((models.home() / "muted.json").exists())
        failing = mock.Mock(returncode=0, stdout="")  # пустой ответ - не "включён"
        with mock.patch.object(mute.subprocess, "run", return_value=failing):
            with self.assertRaises(mute.subprocess.SubprocessError):
                mute.is_muted([], "headset")

    def test_unmute_retried(self):
        """Разовый сбой включения после фразы - повтор, микрофон не остаётся выключенным."""
        real, calls = mute.set_muted, []

        def flaky(prefix, source, muted):
            calls.append(muted)
            if not muted and calls.count(False) == 1:
                raise OSError("связь")
            real(prefix, source, muted)

        with mock.patch.object(mute, "set_muted", side_effect=flaky), mock.patch.object(mute, "UNMUTE_PAUSE_S", 0):
            with mute.Muted() as muted:
                self.assertTrue(self.muted())
        self.assertFalse(self.muted())
        self.assertIsNone(muted.problem)
        self.assertEqual(calls, [True, False, False])
        self.assertFalse((models.home() / "muted.json").exists())

    def test_restore_after_crash(self):
        m = mute.Muted()
        m.__enter__()  # процесс упал посреди фразы: __exit__ не будет
        self.assertTrue(self.muted())
        self.assertEqual(mute.restore_all(), 1)
        self.assertFalse(self.muted())


class NativeMuteTest(unittest.TestCase):
    """Windows и macOS: микрофон этой машины - через API системы (sysmute), не pactl."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = {"dev": False}
        for patcher in (mock.patch.dict(os.environ, {"BORMO_MODELS": self.tmp.name}),
                        mock.patch.object(mute, "target", return_value=(mute.NATIVE, "dev")),
                        mock.patch.object(mute, "TAIL_S", 0),
                        mock.patch.object(mute, "supported", return_value=True),
                        mock.patch.object(mute.sysmute, "is_muted", side_effect=self.state.__getitem__),
                        mock.patch.object(mute.sysmute, "set_muted", side_effect=self.state.__setitem__),
                        mock.patch.object(mute.subprocess, "run", side_effect=AssertionError("pactl не нужен"))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_muted_during_phrase_and_restored(self):
        commands = []
        with mute.Muted(notify=lambda key, command: commands.append(command)):
            self.assertTrue(self.state["dev"])
        self.assertFalse(self.state["dev"])
        self.assertEqual(commands[0][-3:], ["bormotograf.sysmute", "unmute", "dev"])  # сторожу - чем вернуть

    def test_user_muted_stays_muted(self):
        self.state["dev"] = True
        with mute.Muted(notify=lambda key, command: self.fail("не трогали - сторожу нечего сообщать")):
            pass
        self.assertTrue(self.state["dev"])


# рабочий выключает "микрофон" и падает: сторож должен вернуть его
WORKER = r"""
import sys
from bormotograf import supervisor
supervisor.call({"cmd": "muted", "mic": "local:headset", "command": [sys.executable, "-c",
                 "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text('on')", sys.argv[1]]})
sys.exit(1 if len(sys.argv) < 3 else 0)
"""


class SupervisorUnmuteTest(unittest.TestCase):
    def test_supervisor_unmutes_after_worker_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            flag = Path(tmp) / "unmuted"
            env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path), "BORMO_MODELS": tmp}
            runs = Path(tmp) / "runs"
            # первый запуск падает, второй выходит сам (обёртка считает запуски)
            wrapper = (f"import pathlib, subprocess, sys; r = pathlib.Path({str(runs)!r}); "
                       f"n = int(r.read_text()) + 1 if r.exists() else 1; r.write_text(str(n)); "
                       f"sys.exit(subprocess.call([sys.executable, '-c', {WORKER!r}, {str(flag)!r}] + (['ok'] if n > 1 else [])))")
            sup = supervisor.Supervisor([sys.executable, "-c", wrapper], Path(tmp) / "server.json", env=env)
            with mock.patch.object(supervisor, "PING_S", 0.2), mock.patch.dict(os.environ, {"BORMO_MODELS": tmp}):
                self.assertEqual(sup.run(), 0)
            self.assertEqual(flag.read_text(), "on")  # микрофон включён сторожем
            self.assertEqual(sup.muted, {})



class FallbackSayTest(unittest.TestCase):
    def test_say_returns_problem(self):
        """talk.say без фонового процесса отдаёт причину, по которой микрофон не выключился (#141)."""
        from bormotograf import talk

        synth = mock.Mock(rate=22050, return_value=[0.0])
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": tmp, "BORMO_MODELS": tmp}), \
                mock.patch.object(talk.tts, "engine", return_value=synth), \
                mock.patch.object(talk, "play_marked"), \
                mock.patch.object(mute, "supported", return_value=False), \
                mock.patch("sys.stderr"):
            problem = talk.say("текст", mute_mic=True)
            self.assertIn("микрофон не выключить", problem)
            self.assertIsNone(talk.say("текст"))


if __name__ == "__main__":
    unittest.main()
