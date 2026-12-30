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
from unittest import mock

import fakedevices
import numpy as np

from bormotograf.client.server import Relay
from bormotograf.core import helper
from bormotograf.system import audio, mute, native


def device(id, name, loopback=False):
    return audio.Device(str(id), name, loopback)


def found(outputs, mics, loopbacks=(), default_mic=None, default_output=None):
    """Перечень, как его отдаёт помощник: мониторы выходов (PulseAudio) - раньше входов."""
    return audio.Devices(outputs=tuple(outputs), inputs=tuple(loopbacks) + tuple(mics),
                         default_output=default_output or (outputs[0].id if outputs else None),
                         default_input=default_mic.id if default_mic else None)


MAC_SPEAKERS = [device(71, "Mac mini Speakers"), device(85, "BlackHole 2ch")]


class DeviceTest(unittest.TestCase):
    def use(self, devices, platform="darwin"):
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(audio, "devices", return_value=devices))
        stack.enter_context(mock.patch.object(audio.sys, "platform", platform))
        # macOS без process tap (старше 14.2): звук выхода - только BlackHole; с ним - test_native
        stack.enter_context(mock.patch.object(native, "tap_supported", return_value=False))
        stack.enter_context(mock.patch.dict(audio.os.environ, {}, clear=False))
        audio.os.environ.pop("BORMO_MIC", None)
        audio.os.environ.pop("BORMO_SPEAKER", None)
        # запомненные устройства (#169) - во временном каталоге настроек, а не у владельца машины
        config = tempfile.TemporaryDirectory()
        stack.callback(config.cleanup)
        audio.os.environ["XDG_CONFIG_HOME"] = config.name
        self.addCleanup(stack.close)

    def test_mac_numeric_ids(self):
        blackhole_in = device(85, "BlackHole 2ch")
        mic = device(90, "MacBook Pro Microphone")
        self.use(found(MAC_SPEAKERS, [mic, blackhole_in], default_mic=mic))
        self.assertEqual(audio.speaker("blackhole"), MAC_SPEAKERS[1])
        self.assertEqual(audio.microphone(), mic)
        self.assertEqual(audio.microphone("90"), mic)
        self.assertEqual(audio.loopback("BlackHole"), blackhole_in)  # звук звонка - вход BlackHole

    def test_loopback_follows_only_default_output(self):
        """Linux: запись звука выхода идёт за выходом по умолчанию, пока его не выбрали явно (#247)."""
        out, hdmi = device("alsa_output.usb", "Гарнитура"), device("alsa_output.hdmi", "HDMI")
        monitors = [device(f"{d.id}.monitor", f"Monitor of {d.name}", True) for d in (out, hdmi)]
        devices = found([out, hdmi], [device("alsa_input.usb", "Гарнитура")], monitors)
        self.use(devices, platform="linux")
        self.assertEqual((audio.loopback().id, audio.loopback().follow_default), ("alsa_output.usb.monitor", True))
        self.assertFalse(audio.loopback("гарнитура").follow_default)
        with mock.patch.dict(audio.os.environ, {"BORMO_SPEAKER": "hdmi"}):
            self.assertFalse(audio.loopback().follow_default)
        audio.remember(None, "hdmi")
        self.assertFalse(audio.loopback().follow_default)

    def test_loopback_elsewhere_stays(self):
        """Windows: помощник за выходом по умолчанию не следит."""
        out = device("{0}", "Динамики")
        self.use(found([out], [], [device("{0}", "Динамики", True)]), platform="win32")
        self.assertFalse(audio.loopback().follow_default)

    def test_remembered_devices(self):
        """bormo devices --mic/--speaker (#169): запомненное - по умолчанию, переменные и ключи - важнее."""
        out = device("alsa_output.usb-headset", "Гарнитура")
        hdmi = device("alsa_output.hdmi", "HDMI")
        mic = device("alsa_input.usb-headset", "Гарнитура")
        webcam = device("alsa_input.usb-webcam", "Webcam C310")
        self.use(found([out, hdmi], [mic, webcam], default_mic=mic), platform="linux")
        self.assertEqual(audio.remember("webcam", "hdmi"), ["микрофон по умолчанию: Webcam C310",
                                                            "выход по умолчанию: HDMI"])
        self.assertEqual(audio.microphone(), webcam)
        self.assertEqual(audio.speaker(), hdmi)
        self.assertEqual(audio.microphone("Гарнитура"), mic)  # ключ важнее
        with mock.patch.dict(audio.os.environ, {"BORMO_MIC": "Гарнитура"}):
            self.assertEqual(audio.microphone(), mic)  # и переменная
        audio.remember(reset=True)
        self.assertEqual(audio.microphone(), mic)
        self.assertEqual(audio.remembered(), {})

    def test_mic_by_name_prefers_input_over_monitor(self):
        """Часть имени, общая у входа и монитора той же карты, - вход, а не звук выхода (#129)."""
        out = device("alsa_output.pci-0000_00_1f.3.analog-stereo", "Built-in Audio Analog Stereo")
        monitor = device("alsa_output.pci-0000_00_1f.3.analog-stereo.monitor",
                         "Monitor of Built-in Audio Analog Stereo", loopback=True)
        mic = device("alsa_input.pci-0000_00_1f.3.analog-stereo", "Built-in Audio Analog Stereo")
        self.use(found([out], [mic], loopbacks=[monitor], default_mic=mic), platform="linux")
        for spec in ("Built-in", "analog", "pci"):
            self.assertEqual(audio.microphone(spec), mic, spec)
        self.assertEqual(audio.microphone("monitor"), monitor)  # монитор - когда его и просили

    def test_unknown_device_lists_inputs(self):
        mic = device("alsa_input.usb", "USB Audio")
        self.use(found([device("alsa_output.usb", "USB Audio")], [mic], default_mic=mic), platform="linux")
        with self.assertRaises(SystemExit) as error:
            audio.microphone("нет-такого")
        self.assertIn("нет-такого", str(error.exception))
        self.assertIn("USB Audio (alsa_input.usb)", str(error.exception))

    def test_mac_output_with_input_asks_for_microphone(self):
        """macOS спрашивает доступ к микрофону и у того, кто играет в устройство со входом (#255)."""
        listed = found(MAC_SPEAKERS, [device(85, "BlackHole 2ch")])
        speakers, blackhole = listed.outputs
        with mock.patch.object(sys, "platform", "darwin"):
            self.assertIsNone(audio._mic_prompt(speakers, listed))
            text = audio._mic_prompt(blackhole, listed)
        self.assertIn("BlackHole 2ch", text)
        self.assertTrue(Relay.SHOWN.match(text))  # из журнала фонового процесса дойдёт до терминала
        with mock.patch.object(sys, "platform", "linux"):
            self.assertIsNone(audio._mic_prompt(blackhole, listed))

    def test_mac_without_microphone(self):
        self.use(found(MAC_SPEAKERS[:1], []))
        with self.assertRaises(SystemExit) as error:
            audio.microphone()
        self.assertIn("нет микрофона", str(error.exception))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            audio.list_devices()
        self.assertIn("вход - нет", out.getvalue())

    def test_mac_speaker_without_loopback(self):
        self.use(found(MAC_SPEAKERS[:1], [device(90, "USB Microphone")], default_mic=None))
        self.assertEqual(audio.microphone().name, "USB Microphone")  # без входа по умолчанию - первый
        with self.assertRaises(SystemExit) as error:
            audio.loopback()
        self.assertIn("BlackHole", str(error.exception))

    def test_linux_monitor_and_pair(self):
        out = device("alsa_output.usb-headset.analog-stereo", "Гарнитура")
        mic = device("alsa_input.usb-headset.mono-fallback", "Микрофон гарнитуры")
        pair = device("alsa_input.usb-headset.analog-stereo", "Вход гарнитуры")
        monitor = device("alsa_output.usb-headset.analog-stereo.monitor", "Monitor of Гарнитура", loopback=True)
        self.use(found([out], [mic, pair], [monitor], default_mic=mic), platform="linux")
        self.assertEqual(audio.microphone(), pair)  # вход того же устройства, что выход по умолчанию
        self.assertEqual(audio.loopback(), audio.replace(monitor, follow_default=True))

    def test_windows_loopback_has_output_id(self):
        out = device("{0.0.0.00000000}.{a1}", "Динамики")
        loop = device("{0.0.0.00000000}.{a1}", "Динамики", loopback=True)
        mic = device("{0.0.1.00000000}.{b2}", "Микрофон")
        self.use(found([out], [mic], [loop], default_mic=mic), platform="win32")
        self.assertEqual(audio.microphone(), mic)
        self.assertEqual(audio.loopback(), loop)

    def test_parse_helper_json(self):
        parsed = audio.parse_devices(b'{"outputs": [{"id": "77", "name": "Speakers"}], "inputs": '
                                     b'[{"id": "77", "name": "Speakers", "loopback": true}, '
                                     b'{"id": "90", "name": "Mic", "loopback": false}], '
                                     b'"default_output": "77", "default_input": null}')
        self.assertEqual(parsed.outputs, (device(77, "Speakers"),))
        self.assertEqual(parsed.microphones, (device(90, "Mic"),))
        self.assertIsNone(parsed.default_input)


@unittest.skipUnless(fakedevices.supported([native.path()] if native.path() else []),
                     "помощник этой сборки не умеет подменённые устройства")
class HelperDevicesTest(unittest.TestCase):
    """Перечень, запись и воспроизведение - настоящим помощником на подменённых устройствах (#232)."""

    def setUp(self):
        self.fake = fakedevices.FakeDevices(
            [("headset", "Гарнитура"), ("hdmi", "HDMI")],
            [("headset.monitor", "Monitor of Гарнитура", {"loopback": True}), ("mic", "Гарнитура"),
             ("webcam", "Веб-камера")])
        self.fake.write()
        self.addCleanup(self.fake.cleanup)
        for patcher in (mock.patch.dict(os.environ, {**self.fake.env, "XDG_CONFIG_HOME": self.fake.path.as_posix()}),
                        # macOS: без Бормотограф.app - общее приложение не пересобирать из этой сборки помощника
                        mock.patch.object(native, "app", return_value=None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("BORMO_MIC", "BORMO_SPEAKER"):
            os.environ.pop(name, None)

    def test_devices_from_helper(self):
        listed = audio.devices()
        self.assertEqual([d.name for d in listed.outputs], ["Гарнитура", "HDMI"])
        self.assertEqual([d.name for d in listed.microphones], ["Гарнитура", "Веб-камера"])
        self.assertEqual(audio.microphone("камера").id, "webcam")

    def test_frames_from_input(self):
        tone = np.sin(np.arange(4800) * 2 * np.pi * 440 / 48000).astype(np.float32) * 0.5
        self.fake.sound("mic", tone)
        stop = threading.Event()
        got = []
        for frame in audio.frames(audio.microphone(), stop, rate=16000, block=480):
            got.append(frame)
            if len(got) == 10:
                stop.set()
        joined = np.concatenate(got)
        self.assertEqual(len(joined), 4800)
        self.assertGreater(np.abs(joined[:1500]).max(), 0.4)  # 0.1 с тона
        self.assertEqual(np.abs(joined[1700:]).max(), 0.0)  # потом тишина

    def test_play_whole_on_chosen_output(self):
        audio_ = np.full(16000, 0.25, np.float32)
        t0 = time.monotonic()
        starts = []
        self.assertFalse(audio.play(audio_, 16000, spec="hdmi", stop=threading.Event(), on_start=starts.append))
        took = time.monotonic() - t0
        self.assertGreaterEqual(took, 0.95)
        self.assertLess(took, 1.5)
        self.assertEqual(len(starts), 1)
        played = self.fake.played("hdmi")
        self.assertEqual(len(played), 16000)
        self.assertAlmostEqual(float(played.mean()), 0.25, places=3)
        self.assertEqual(len(self.fake.played("headset")), 0)

    def test_play_interrupted(self):
        stop = threading.Event()
        threading.Timer(0.5, stop.set).start()
        t0 = time.monotonic()
        self.assertTrue(audio.play(np.zeros(16000 * 5, np.float32), 16000, stop=stop))
        self.assertLess(time.monotonic() - t0, 0.5 + audio.PLAY_BUFFER_S + 0.3)
        played = len(self.fake.played("headset")) / 16000
        self.assertGreater(played, 0.3)
        self.assertLess(played, 0.5 + audio.PLAY_BUFFER_S)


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
        """Причина сбоя помощника - его словами, без приставки "помощник: "."""
        stderr = ("помощник: нет связи со звуковым сервером (PulseAudio или PipeWire): он не запущен "
                  "или процессу не виден его сокет (XDG_RUNTIME_DIR, PULSE_SERVER): /x/pulse/native\n").encode()
        failed = mock.Mock(returncode=1, stdout=b"", stderr=stderr)
        with mock.patch.object(audio.subprocess, "run", return_value=failed), \
                mock.patch.object(helper, "path", return_value=Path("/x/bormotograf")), \
                self.assertRaises(SystemExit) as caught:
            audio.devices()
        self.assertTrue(str(caught.exception).startswith("нет связи со звуковым сервером"), caught.exception)


if __name__ == "__main__":
    unittest.main()
