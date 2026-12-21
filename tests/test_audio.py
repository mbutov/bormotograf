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

from bormotograf import audio, mute, native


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


@unittest.skipUnless(sys.platform.startswith("linux"), "подменный ssh - скрипт sh")
class SshPlayTest(unittest.TestCase):
    """Ответ агента по --ssh с перебиванием: в темпе воспроизведения, обрыв и ошибки ssh (#17)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.got = Path(self.tmp.name) / "got"
        patcher = mock.patch.dict(os.environ, {"PATH": f"{self.tmp.name}{os.pathsep}{os.environ['PATH']}"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_ssh(self, body):
        ssh = Path(self.tmp.name) / "ssh"
        ssh.write_text(f"#!/bin/sh\n{body}\n")
        ssh.chmod(ssh.stat().st_mode | stat.S_IEXEC)

    def test_interrupted_answer_not_sent_ahead(self):
        """Перебили на 0.5 с из 10: на ту машину ушло полсекунды звука с запасом, а не весь ответ."""
        import time

        import numpy as np

        self.fake_ssh(f'cat > "{self.got}"')
        rate = 16000
        stop, stopped_at = threading.Event(), []

        def interrupt():
            stopped_at.append(time.monotonic())
            stop.set()

        threading.Timer(0.5, interrupt).start()
        started = time.monotonic()
        self.assertTrue(audio.play(np.zeros(rate * 10, dtype=np.float32), rate, host="laptop", stop=stop))
        self.assertLess(time.monotonic() - stopped_at[0], 1.0)
        sent_s = self.got.stat().st_size / 2 / rate
        # граница - от фактического обрыва: таймер на загруженной машине срабатывает позже (#164)
        self.assertLess(sent_s, stopped_at[0] - started + audio.SSH_AHEAD_S + 2 * audio.PLAY_CHUNK_S)

    def test_slow_ssh_not_sent_ahead_by_connect_time(self):
        """ssh подключался 1 с, перебили через 0.5 с после начала звука: вперёд ушло не больше
        SSH_AHEAD_S, а не ещё и время подключения (#132)."""
        import numpy as np

        self.fake_ssh(f'sleep 1; echo bormo-start; cat > "{self.got}"')
        rate = 16000
        stop, marked = threading.Event(), []

        def on_start(t):
            marked.append(time.monotonic())
            threading.Timer(0.5, stop.set).start()

        self.assertTrue(audio.play(np.zeros(rate * 10, dtype=np.float32), rate, host="laptop", stop=stop,
                                   on_start=on_start))
        sent_s = self.got.stat().st_size / 2 / rate
        # граница - от фактического обрыва: таймер на загруженной машине срабатывает позже (#164)
        self.assertLess(sent_s, time.monotonic() - marked[0] + audio.SSH_AHEAD_S + 2 * audio.PLAY_CHUNK_S)

    def test_very_slow_ssh_still_paced_from_mark(self):
        """ssh подключался 6 с: темп - всё равно от отметки, а не от запуска ssh (#132)."""
        import numpy as np

        self.fake_ssh(f'sleep 6; echo bormo-start; cat > "{self.got}"')
        rate = 16000
        stop, marked = threading.Event(), []

        def on_start(t):
            marked.append(time.monotonic())
            threading.Timer(0.5, stop.set).start()

        self.assertTrue(audio.play(np.zeros(rate * 20, dtype=np.float32), rate, host="laptop", stop=stop,
                                   on_start=on_start))
        sent_s = self.got.stat().st_size / 2 / rate
        stopped_after = time.monotonic() - marked[0]
        self.assertLess(sent_s, stopped_after + audio.SSH_AHEAD_S + 2 * audio.PLAY_CHUNK_S)

    def test_without_interrupt_start_from_mark_and_errors_reported(self):
        """say --ssh без перебивания: начало образца - тоже по отметке, сбой ssh - понятное сообщение (#132)."""
        import time

        import numpy as np

        self.fake_ssh(f'sleep 0.4; echo bormo-start; cat > "{self.got}"')
        starts = []
        before = time.time()
        self.assertFalse(audio.play(np.zeros(1600, dtype=np.float32), 16000, host="laptop", on_start=starts.append))
        self.assertGreaterEqual(starts[0] - before, 0.35)
        self.fake_ssh("cat > /dev/null; exit 255")
        with self.assertRaises(SystemExit):
            audio.play(np.zeros(1600, dtype=np.float32), 16000, host="laptop")

    def test_start_time_from_remote_mark(self):
        """Начало звука для образца голоса агента - по приходу отметки той машины (#87, #96)."""
        import time

        import numpy as np

        self.fake_ssh(f'sleep 0.4; echo bormo-start; cat > "{self.got}"')
        starts = []
        before = time.time()
        audio.play(np.zeros(1600, dtype=np.float32), 16000, host="laptop", stop=threading.Event(),
                   on_start=starts.append)
        self.assertEqual(len(starts), 1)
        self.assertGreaterEqual(starts[0] - before, 0.35)
        self.assertLess(starts[0] - before, 0.4 + audio.SSH_LATENCY_MS / 1000 / 2)  # без буфера pacat
        self.fake_ssh(f'cat > "{self.got}"')  # без отметки (старый ssh-сервер, сбой) - время запуска ssh
        starts.clear()
        before = time.time()
        audio.play(np.zeros(1600, dtype=np.float32), 16000, host="laptop", stop=threading.Event(),
                   on_start=starts.append)
        self.assertEqual(len(starts), 1)
        self.assertLess(abs(starts[0] - before), 0.2)

    def test_ssh_failure_reported(self):
        import numpy as np

        self.fake_ssh("cat > /dev/null; exit 255")
        with self.assertRaises(SystemExit) as e:
            audio.play(np.zeros(1600, dtype=np.float32), 16000, host="laptop", stop=threading.Event())
        self.assertIn("laptop", str(e.exception.code))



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
