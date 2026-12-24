"""Микрофон выключен на время подсказки: подменный pactl, возврат после сбоя."""

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bormotograf.client import supervisor
from bormotograf.core import models
from bormotograf.system import mute, sysmute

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
        self.assertEqual(commands[0][-3:], ["bormotograf.system.sysmute", "unmute", "dev"])  # сторожу - чем вернуть

    def test_user_muted_stays_muted(self):
        self.state["dev"] = True
        with mute.Muted(notify=lambda key, command: self.fail("не трогали - сторожу нечего сообщать")):
            pass
        self.assertTrue(self.state["dev"])


class RestoreAllTest(unittest.TestCase):
    """Возврат по отметке после сбоя: из muted.json уходит только то, что вернулось."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for patcher in (mock.patch.dict(os.environ, {"BORMO_MODELS": self.tmp.name}), mock.patch("sys.stderr")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def marks(self):
        path = models.home() / "muted.json"
        return set(json.loads(path.read_text(encoding="utf-8"))) if path.exists() else set()

    def command(self, code, name="done"):
        flag = Path(self.tmp.name) / name
        script = f"import pathlib; pathlib.Path({str(flag)!r}).write_text('on'); raise SystemExit({code})"
        return [sys.executable, "-c", script]

    def test_failed_command_keeps_mark(self):
        """ssh к выключенному ноутбуку (код 255), нет pactl: отметка остаётся до следующей попытки."""
        mute.remember("laptop:@DEFAULT_SOURCE@", self.command(255))
        mute.remember("local:gone", ["/nonexistent/pactl", "set-source-mute", "gone", "0"])
        mute.remember("local:headset", self.command(0))
        self.assertEqual(mute.restore_all(), 1)
        self.assertEqual(self.marks(), {"laptop:@DEFAULT_SOURCE@", "local:gone"})
        self.assertTrue((Path(self.tmp.name) / "done").exists())

    def test_success_removes_mark(self):
        mute.remember("laptop:@DEFAULT_SOURCE@", self.command(255))
        self.assertEqual(mute.restore_all(), 0)
        mute.remember("laptop:@DEFAULT_SOURCE@", self.command(0))  # ноутбук включили
        self.assertEqual(mute.restore_all(), 1)
        self.assertFalse((models.home() / "muted.json").exists())
        self.assertEqual(mute.restore_all(), 0)

    def test_concurrent_remember_not_lost(self):
        """Пока идут команды, remember() добавил отметку или сменил команду: они остаются."""
        mute.remember("local:headset", self.command(0))
        mute.remember("volume:local:headset", self.command(0, "volume"))
        real = mute.subprocess.run

        def run(command, **kwargs):
            if command == self.command(0, "volume"):
                mute.remember("laptop:@DEFAULT_SOURCE@", self.command(0, "laptop"))
                mute.remember("volume:local:headset", self.command(0, "volume2"))
            return real(command, **kwargs)

        with mock.patch.object(mute.subprocess, "run", side_effect=run):
            self.assertEqual(mute.restore_all(), 2)
        self.assertEqual(self.marks(), {"laptop:@DEFAULT_SOURCE@", "volume:local:headset"})


# подменный CoreAudio для `python -m bormotograf.system.sysmute`: процесс считает себя macOS, а вместо
# библиотеки системы - состояние входов в файле; на устройствах из "broken" запись не проходит
FAKE_COREAUDIO = r"""
import ctypes, json, os, sys, types

STATE = os.environ["BORMO_FAKE_COREAUDIO"]
sys.platform = "darwin"


def _name(address):
    return address._obj.selector.to_bytes(4, "big").decode()


def _has(device, address):
    return int(address._obj.element == 0)


def _get(device, address, qualifier_size, qualifier, size, value):
    with open(STATE, encoding="utf-8") as file:
        value._obj.value = json.load(file)[str(device)][_name(address)]
    return 0


def _set(device, address, qualifier_size, qualifier, size, value):
    with open(STATE, encoding="utf-8") as file:
        state = json.load(file)
    if device in state["broken"]:
        return 560947818  # kAudioHardwareBadObjectError
    state[str(device)][_name(address)] = value._obj.value
    with open(STATE, "w", encoding="utf-8") as file:
        json.dump(state, file)
    return 0


LIB = types.SimpleNamespace(AudioObjectHasProperty=_has, AudioObjectGetPropertyData=_get,
                            AudioObjectSetPropertyData=_set)
_cdll = ctypes.CDLL
ctypes.CDLL = lambda path, *args, **kwargs: LIB if "CoreAudio" in path else _cdll(path, *args, **kwargs)
"""


class NativeRestoreTest(unittest.TestCase):
    """Windows и macOS: сторож выполняет `python -m bormotograf.system.sysmute unmute|volume` - настоящим процессом,
    с подменённым API системы (CoreAudio), без звуковых устройств."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        site = Path(self.tmp.name) / "site"
        site.mkdir()
        (site / "sitecustomize.py").write_text(FAKE_COREAUDIO, encoding="utf-8")
        self.coreaudio = Path(self.tmp.name) / "coreaudio.json"
        self.coreaudio.write_text(json.dumps({"42": {"mute": 1, "volm": 0.9}, "13": {"mute": 1},
                                              "broken": [13]}), encoding="utf-8")
        for patcher in (mock.patch.dict(os.environ, {"BORMO_MODELS": self.tmp.name,
                                                     "BORMO_FAKE_COREAUDIO": str(self.coreaudio),
                                                     "PYTHONPATH": os.pathsep.join([str(site), *sys.path])}),
                        mock.patch("sys.stderr")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_restore_runs_sysmute(self):
        mute.remember("local:42", sysmute.unmute_command("42"))
        mute.remember("volume:local:42", sysmute.volume_command("42", 0.4))
        mute.remember("local:13", sysmute.unmute_command("13"))  # CoreAudio отказал: отметка остаётся
        self.assertEqual(mute.restore_all(), 2)
        state = json.loads(self.coreaudio.read_text(encoding="utf-8"))
        self.assertEqual(state["42"]["mute"], 0)
        self.assertAlmostEqual(state["42"]["volm"], 0.4, places=4)
        self.assertEqual(state["13"]["mute"], 1)
        self.assertEqual(set(json.loads((models.home() / "muted.json").read_text(encoding="utf-8"))),
                         {"local:13"})

    def test_restore_runs_command_of_previous_version(self):
        # bormo до 0.19.0 записывал старый путь модуля; выполняет его уже новая версия (#223)
        mute.remember("local:42", [sys.executable, "-m", "bormotograf.sysmute", "unmute", "42"])
        mute.remember("volume:local:42", [sys.executable, "-m", "bormotograf.sysmute", "volume", "42", "0.4000"])
        self.assertEqual(mute.restore_all(), 2)
        state = json.loads(self.coreaudio.read_text(encoding="utf-8"))
        self.assertEqual(state["42"]["mute"], 0)
        self.assertAlmostEqual(state["42"]["volm"], 0.4, places=4)


# рабочий выключает "микрофон" и падает: сторож должен вернуть его
WORKER = r"""
import sys
from bormotograf.client import supervisor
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
        from bormotograf.commands import talk

        synth = mock.Mock(rate=22050, return_value=[0.0])
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": tmp, "BORMO_MODELS": tmp}), \
                mock.patch.object(talk.tts, "engine", return_value=synth), \
                mock.patch.object(talk.playback, "play_marked"), \
                mock.patch.object(mute, "supported", return_value=False), \
                mock.patch("sys.stderr"):
            problem = talk.say("текст", mute_mic=True)
            self.assertIn("микрофон не выключить", problem)
            self.assertIsNone(talk.say("текст"))


if __name__ == "__main__":
    unittest.main()
