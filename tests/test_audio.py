"""Выбор устройств звука: id в PulseAudio и WASAPI - строки, в CoreAudio (macOS) - числа."""

import contextlib
import io
import unittest
from types import SimpleNamespace
from unittest import mock

from bormotograf import audio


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
        return self.mics + (self.loopbacks if include_loopback else [])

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
        stack.enter_context(mock.patch.dict(audio.os.environ, {}, clear=False))
        audio.os.environ.pop("BORMO_MIC", None)
        audio.os.environ.pop("BORMO_SPEAKER", None)
        self.addCleanup(stack.close)

    def test_mac_numeric_ids(self):
        blackhole_in = device(85, "BlackHole 2ch")
        mic = device(90, "MacBook Pro Microphone")
        self.use(FakeSoundcard(MAC_SPEAKERS, [mic, blackhole_in], default_mic=mic))
        self.assertIs(audio.speaker("blackhole"), MAC_SPEAKERS[1])
        self.assertIs(audio.microphone(), mic)
        self.assertIs(audio.microphone("90"), mic)
        self.assertIs(audio.loopback("BlackHole"), blackhole_in)  # звук звонка - вход BlackHole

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


if __name__ == "__main__":
    unittest.main()
