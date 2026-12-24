"""Выбор устройств звука: id в PulseAudio и WASAPI - строки, в CoreAudio (macOS) - числа."""

import contextlib
import io
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from bormotograf.system import audio, mute, native


def device(id, name, loopback=False):
    return SimpleNamespace(id=id, name=name, isloopback=loopback)


class FakeSoundcard:
    def __init__(self, speakers, mics, loopbacks=(), default_mic=None):
        self.speakers, self.mics, self.loopbacks, self.default_mic = speakers, mics, list(loopbacks), default_mic

    def all_speakers(self):
        return self.speakers

    def default_speaker(self):
        return self.speakers[0]

    def all_microphones(self, include_loopback=False):
        # как PulseAudio: мониторы выходов - раньше входов
        return (self.loopbacks if include_loopback else []) + self.mics

    def default_microphone(self):
        if self.default_mic is None:
            raise AssertionError("Core Audio does not have the requested property")  # как soundcard в macOS
        return self.default_mic


MAC_SPEAKERS = [device(71, "Mac mini Speakers"), device(85, "BlackHole 2ch")]


class DeviceTest(unittest.TestCase):
    def use(self, fake, platform="darwin"):
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(audio, "_sc", return_value=fake))
        stack.enter_context(mock.patch.object(audio.sys, "platform", platform))
        # macOS без помощника bormotograf (старше 14.2): звук выхода - только BlackHole; с ним - test_native
        stack.enter_context(mock.patch.object(native, "tap_supported", return_value=False))
        stack.enter_context(mock.patch.dict(audio.os.environ, {}, clear=False))
        audio.os.environ.pop("BORMO_MIC", None)
        audio.os.environ.pop("BORMO_SPEAKER", None)
        # запомненные устройства (#169) - во временном каталоге настроек, а не у владельца машины
        import tempfile

        config = tempfile.TemporaryDirectory()
        stack.callback(config.cleanup)
        audio.os.environ["XDG_CONFIG_HOME"] = config.name
        # выбор устройства - как в фоновом процессе под Бормотограф.app: без обёртки app_device (test_native)
        audio.os.environ["BORMO_NATIVE_APP"] = "/Applications/Бормотограф.app/Contents/MacOS/bormotograf"
        self.addCleanup(stack.close)

    def test_mac_numeric_ids(self):
        blackhole_in = device(85, "BlackHole 2ch")
        mic = device(90, "MacBook Pro Microphone")
        self.use(FakeSoundcard(MAC_SPEAKERS, [mic, blackhole_in], default_mic=mic))
        self.assertIs(audio.speaker("blackhole"), MAC_SPEAKERS[1])
        self.assertIs(audio.microphone(), mic)
        self.assertIs(audio.microphone("90"), mic)
        self.assertIs(audio.loopback("BlackHole"), blackhole_in)  # звук звонка - вход BlackHole

    def test_remembered_devices(self):
        """bormo devices --mic/--speaker (#169): запомненное - по умолчанию, переменные и ключи - важнее."""
        out = device("alsa_output.usb-headset", "Гарнитура")
        hdmi = device("alsa_output.hdmi", "HDMI")
        mic = device("alsa_input.usb-headset", "Гарнитура")
        webcam = device("alsa_input.usb-webcam", "Webcam C310")
        self.use(FakeSoundcard([out, hdmi], [mic, webcam], default_mic=mic), platform="linux")
        self.assertEqual(audio.remember("webcam", "hdmi"), ["микрофон по умолчанию: Webcam C310",
                                                            "выход по умолчанию: HDMI"])
        self.assertIs(audio._microphone(), webcam)
        self.assertIs(audio.speaker(), hdmi)
        self.assertIs(audio._microphone("Гарнитура"), mic)  # ключ важнее
        with mock.patch.dict(audio.os.environ, {"BORMO_MIC": "Гарнитура"}):
            self.assertIs(audio._microphone(), mic)  # и переменная
        audio.remember(reset=True)
        self.assertIs(audio._microphone(), mic)
        self.assertEqual(audio.remembered(), {})

    def test_mic_by_name_prefers_input_over_monitor(self):
        """Часть имени, общая у входа и монитора той же карты, - вход, а не звук выхода (#129)."""
        out = device("alsa_output.pci-0000_00_1f.3.analog-stereo", "Built-in Audio Analog Stereo")
        monitor = device("alsa_output.pci-0000_00_1f.3.analog-stereo.monitor",
                         "Monitor of Built-in Audio Analog Stereo", loopback=True)
        mic = device("alsa_input.pci-0000_00_1f.3.analog-stereo", "Built-in Audio Analog Stereo")
        self.use(FakeSoundcard([out], [mic], loopbacks=[monitor], default_mic=mic), platform="linux")
        for spec in ("Built-in", "analog", "pci"):
            self.assertIs(audio.microphone(spec), mic, spec)
        self.assertIs(audio.microphone("monitor"), monitor)  # монитор - когда его и просили

    def test_mac_without_microphone(self):
        self.use(FakeSoundcard(MAC_SPEAKERS[:1], []))
        with self.assertRaises(SystemExit) as error:
            audio.microphone()
        self.assertIn("нет микрофона", str(error.exception))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            audio.list_devices()
        self.assertIn("вход - нет", out.getvalue())

    def test_mac_speaker_without_loopback(self):
        self.use(FakeSoundcard(MAC_SPEAKERS[:1], [device(90, "USB Microphone")], default_mic=None))
        self.assertEqual(audio.microphone().name, "USB Microphone")  # без входа по умолчанию - первый
        with self.assertRaises(SystemExit) as error:
            audio.loopback()
        self.assertIn("BlackHole", str(error.exception))

    def test_linux_monitor_and_pair(self):
        out = device("alsa_output.usb-headset.analog-stereo", "Гарнитура")
        mic = device("alsa_input.usb-headset.mono-fallback", "Микрофон гарнитуры")
        pair = device("alsa_input.usb-headset.analog-stereo", "Вход гарнитуры")
        monitor = device("alsa_output.usb-headset.analog-stereo.monitor", "Monitor of Гарнитура", loopback=True)
        self.use(FakeSoundcard([out], [mic, pair], [monitor], default_mic=mic), platform="linux")
        self.assertIs(audio.microphone(), pair)  # вход того же устройства, что выход по умолчанию
        self.assertIs(audio.loopback(), monitor)


class InterruptiblePlayTest(unittest.TestCase):
    def test_mac_player_block_within_coreaudio_limit(self):
        """Прерываемое воспроизведение (chat --interrupt) в macOS - буфер не больше 512 кадров (#90)."""
        opened = []

        class Player:
            def __init__(self, samplerate, blocksize):
                opened.append(blocksize)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def play(self, chunk, wait=True):
                pass

        spk = SimpleNamespace(name="Mac mini Speakers", player=Player)
        for platform, limit in (("darwin", audio.MAC_MAX_BLOCK), ("linux", None)):
            opened.clear()
            with mock.patch.object(audio, "speaker", return_value=spk), \
                    mock.patch.object(audio.sys, "platform", platform):
                self.assertFalse(audio.play([0.0] * 22050, 22050, stop=threading.Event()))
            self.assertEqual(opened, [limit or int(audio.PLAY_BUFFER_S * 22050)])

    def test_mac_queue_fed_ahead_without_gaps(self):
        """macOS: куски - в очередь без ожидания, с запасом вперёд по часам (#92); перебили - сразу."""
        calls = []

        class Player:
            def __init__(self, samplerate, blocksize):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                calls.append("closed")
                return False

            def play(self, chunk, wait=True):
                calls.append((len(chunk), wait, time.monotonic()))

        spk = SimpleNamespace(name="Mac mini Speakers", player=Player)
        rate = 8000
        with mock.patch.object(audio, "speaker", return_value=spk), mock.patch.object(audio.sys, "platform", "darwin"):
            t0 = time.monotonic()
            self.assertFalse(audio.play(np.zeros(rate, np.float32), rate, stop=threading.Event()))
            took = time.monotonic() - t0
        plays = [c for c in calls if c != "closed"]
        self.assertEqual(sum(n for n, _, _ in plays), rate)
        self.assertTrue(all(w is False for _, w, _ in plays))  # play() не ждёт, пока кусок прозвучит
        # первые куски - сразу (запас PLAY_BUFFER_S), остальные - в темпе звука
        self.assertLess(plays[2][2] - t0, audio.PLAY_CHUNK_S)  # в темпе третий кусок ушёл бы позже (#164)
        self.assertGreater(plays[-1][2] - t0, 1.0 - audio.PLAY_CHUNK_S - audio.PLAY_BUFFER_S - 0.05)
        self.assertGreater(took, 0.95)  # вернулся, когда очередь доиграла
        self.assertEqual(calls[-1], "closed")

        calls.clear()
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        with mock.patch.object(audio, "speaker", return_value=spk), mock.patch.object(audio.sys, "platform", "darwin"):
            t0 = time.monotonic()
            self.assertTrue(audio.play(np.zeros(rate * 5, np.float32), rate, stop=stop))
            self.assertLess(time.monotonic() - t0, 0.3 + 1.0)  # перебили - не доигрывает очередь (5 с)


@unittest.skipUnless(sys.platform.startswith("linux"), "подменный ssh - скрипт sh")
class SshFramesTest(unittest.TestCase):
    def test_failure_reason_reaches_caller(self):
        """ssh не подключился: причина из stderr ssh, а не просто "процесс захвата завершился" (#24)."""
        with tempfile.TemporaryDirectory() as tmp:
            ssh = Path(tmp) / "ssh"
            ssh.write_text("#!/bin/sh\necho 'ssh: connect to host laptop port 22: No route to host' >&2\nexit 255\n")
            ssh.chmod(ssh.stat().st_mode | stat.S_IEXEC)
            with mock.patch.dict(os.environ, {"PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}"}), \
                    self.assertRaises(SystemExit) as e:
                list(audio.ssh_frames("laptop", threading.Event()))
        self.assertIn("No route to host", str(e.exception.code))
        self.assertIn("laptop", str(e.exception.code))

    def test_timed_blocks_from_helper(self):
        """Помощник той машины отдаёт блоки со временем: кадры в нужной частоте, обрыв - с причиной (#224)."""
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "listen.py"
            script.write_text(
                "import struct, sys, time\n"
                "for i in range(10):\n"
                "    sys.stdout.buffer.write(struct.pack('<dI', time.time(), 640) + bytes(640))\n"
                "sys.stdout.flush(); sys.stderr.write('Connection to laptop closed\\n'); sys.exit(255)\n")
            ssh = Path(tmp) / "ssh"
            ssh.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}"\n')
            ssh.chmod(ssh.stat().st_mode | stat.S_IEXEC)
            got = []
            with mock.patch.dict(os.environ, {"PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}"}), \
                    mock.patch("bormotograf.system.remote.helper", return_value="/fake/bormotograf"), \
                    self.assertRaises(SystemExit) as e:
                got.extend(audio.ssh_frames("laptop", threading.Event()))  # до обрыва - остаются
        self.assertEqual(sum(len(f) for f in got) // audio.FRAME, 3200 // audio.FRAME)  # 10 блоков по 20 мс
        self.assertIn("Connection to laptop closed", str(e.exception.code))

    def test_host_is_not_an_option(self):
        """--ssh '-oProxyCommand=...': имя машины после "--", ssh не примет его за параметр (#69)."""
        with tempfile.TemporaryDirectory() as tmp:
            ssh = Path(tmp) / "ssh"
            ssh.write_text('#!/bin/sh\necho "argv: $*" >&2\nexit 255\n')
            ssh.chmod(ssh.stat().st_mode | stat.S_IEXEC)
            with mock.patch.dict(os.environ, {"PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}"}), \
                    self.assertRaises(SystemExit) as e:
                list(audio.ssh_frames("-oProxyCommand=x", threading.Event()))
        self.assertIn(" -- -oProxyCommand=x", str(e.exception.code))
        self.assertEqual(mute.target(host="-oProxyCommand=x")[0][-2:], ["--", "-oProxyCommand=x"])

    def test_timeouts(self):
        """Недоступная машина и оборванная связь - не минуты ожидания: сроки ssh заданы (#211)."""
        with tempfile.TemporaryDirectory() as tmp:
            ssh = Path(tmp) / "ssh"
            ssh.write_text('#!/bin/sh\necho "argv: $*" >&2\nexit 255\n')
            ssh.chmod(ssh.stat().st_mode | stat.S_IEXEC)
            with mock.patch.dict(os.environ, {"PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}"}), \
                    self.assertRaises(SystemExit) as e:
                list(audio.ssh_frames("laptop", threading.Event()))
        for option in ("ConnectTimeout=", "ServerAliveInterval=", "ServerAliveCountMax="):
            self.assertIn(option, str(e.exception.code))
            self.assertIn(option, " ".join(mute.target(host="laptop")[0]))


# Подменный ssh: ведёт себя как `bormotograf play` на той машине (native/play.rs) - кадры
# из stdin, отметки start и end, обрыв без end - "stopped"; играет в 20 раз быстрее.
FAKE_PLAYER = r"""
import sys, time
log = open(sys.argv[1], "a")
mode = sys.argv[2]
if mode == "fail":
    sys.stderr.write("ssh: connect to host laptop: No route to host\n"); sys.exit(255)
rate = int(sys.argv[-1].rsplit(" ", 1)[-1])
started, began, played = False, 0.0, 0.0
while True:
    line = sys.stdin.buffer.readline()
    if not line:
        log.write("stopped\n"); sys.exit(0)
    if line == b"end\n":
        break
    size = int(line.split()[1])
    data = sys.stdin.buffer.read(size)
    if len(data) < size:
        log.write("stopped\n"); sys.exit(0)
    log.write(f"chunk {size}\n"); log.flush()
    if not started:
        started = True; print("start", flush=True); began = time.monotonic()
    played += size / 2 / rate / 20
# куски пришли быстрее звука: доигрывает, а закрытый до конца stdin - по-прежнему "замолчать"
import select
while time.monotonic() < began + played:
    if select.select([sys.stdin], [], [], 0.02)[0] and not sys.stdin.buffer.read(1):
        log.write("stopped\n"); sys.exit(0)
print("end", flush=True)
log.write("end\n")
"""


@unittest.skipUnless(sys.platform.startswith("linux"), "подменный ssh - скрипт sh")
class SshPlayTest(unittest.TestCase):
    """Ответ агента по --ssh: кусками через помощника на той машине, обрыв и ошибки ssh (#224)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = Path(self.tmp.name) / "log"
        patcher = mock.patch.dict(os.environ, {"PATH": f"{self.tmp.name}{os.pathsep}{os.environ['PATH']}"})
        patcher.start()
        self.addCleanup(patcher.stop)
        helper = mock.patch("bormotograf.system.remote.helper", return_value="/fake/bormotograf")
        helper.start()
        self.addCleanup(helper.stop)

    def fake_ssh(self, mode="play", delay_s=0.0):
        script = Path(self.tmp.name) / "player.py"
        script.write_text(FAKE_PLAYER)
        ssh = Path(self.tmp.name) / "ssh"
        ssh.write_text(f'#!/bin/sh\nsleep {delay_s}\nexec "{sys.executable}" "{script}" "{self.log}" {mode} "$@"\n')
        ssh.chmod(ssh.stat().st_mode | stat.S_IEXEC)

    def events(self):
        return self.log.read_text().split() if self.log.exists() else []

    def test_whole_answer_played_in_pieces(self):
        self.fake_ssh()
        starts = []
        speech = np.sin(np.arange(16000 * 10) / 5).astype(np.float32) * 0.3
        self.assertFalse(audio.play(speech, 16000, host="laptop", on_start=starts.append))
        log = self.events()
        self.assertEqual(log[-1], "end")
        sizes = [int(n) for n in log[1:-1:2]]
        self.assertGreater(len(sizes), 2)  # кусками, а не одним
        self.assertEqual(sum(sizes), 16000 * 10 * 2)
        self.assertEqual(len(starts), 1)

    def test_interrupted_answer_stops_there(self):
        """Перебили: помощник видит закрытый stdin без end и смолкает, play возвращает True быстро."""
        self.fake_ssh()
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        began = time.monotonic()
        speech = np.zeros(16000 * 200, dtype=np.float32)  # 200 с, в подмене - 10 с
        self.assertTrue(audio.play(speech, 16000, host="laptop", stop=stop))
        self.assertLess(time.monotonic() - began, 3)
        self.assertEqual(self.events()[-1], "stopped")

    def test_interrupted_after_all_pieces_sent(self):
        """Сеть быстрее звука: все куски и end ушли сразу, а перебили позже - звук всё равно обрывается."""
        self.fake_ssh()
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        speech = np.zeros(16000 * 40, dtype=np.float32)  # 40 с, в подмене - 2 с, пересылка - мгновенно
        self.assertTrue(audio.play(speech, 16000, host="laptop", stop=stop))
        self.assertEqual(self.events()[-1], "stopped")

    def test_start_mark_from_remote(self):
        """Начало звука - по отметке помощника, а не по запуску ssh."""
        self.fake_ssh(delay_s=0.4)
        starts = []
        before = time.time()
        audio.play(np.zeros(1600, dtype=np.float32), 16000, host="laptop", on_start=starts.append)
        self.assertEqual(len(starts), 1)
        self.assertGreaterEqual(starts[0] - before, 0.35)

    def test_ssh_failure_reported(self):
        self.fake_ssh("fail")
        with self.assertRaises(SystemExit) as e:
            audio.play(np.zeros(1600, dtype=np.float32), 16000, host="laptop", stop=threading.Event())
        self.assertIn("laptop", str(e.exception.code))
        self.assertIn("No route to host", str(e.exception.code))


class RuntimeDirTest(unittest.TestCase):
    """Окружение без XDG_RUNTIME_DIR (расширение Claude Desktop, #103)."""

    def test_default_runtime_dir(self):
        import bormotograf

        with mock.patch.dict(os.environ, {}, clear=False), mock.patch("sys.platform", "linux"), \
                mock.patch("os.path.isdir", return_value=True), mock.patch("os.access", return_value=True), \
                mock.patch("os.getuid", return_value=1234, create=True):
            os.environ.pop("XDG_RUNTIME_DIR", None)
            bormotograf._runtime_dir()
            self.assertEqual(os.environ["XDG_RUNTIME_DIR"], "/run/user/1234")
            os.environ["XDG_RUNTIME_DIR"] = "/свой"
            bormotograf._runtime_dir()
            self.assertEqual(os.environ["XDG_RUNTIME_DIR"], "/свой")  # заданную не трогаем
        with mock.patch.dict(os.environ, {}, clear=False), mock.patch("sys.platform", "darwin"):
            os.environ.pop("XDG_RUNTIME_DIR", None)
            bormotograf._runtime_dir()
            self.assertNotIn("XDG_RUNTIME_DIR", os.environ)  # не Linux - не нужна

    def test_sound_server_unreachable_explained(self):
        import builtins

        real_import = builtins.__import__

        def failing(name, *args, **kwargs):
            if name == "soundcard":
                raise AssertionError
            return real_import(name, *args, **kwargs)

        with mock.patch.object(builtins, "__import__", failing), self.assertRaises(SystemExit) as caught:
            audio._sc()
        self.assertIn("нет связи со звуковым сервером", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
