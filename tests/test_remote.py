"""Ответ на другой машине (#224): нарезка по паузам, частота для сети, доставка помощника."""

import contextlib
import hashlib
import io
import os
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

import numpy as np

from bormotograf.system import remote


def speech_with_pauses(rate, phrases_s, pause_s=0.3):
    """Тон фразами заданной длины с тишиной между ними; [(начало паузы, конец паузы)] в сэмплах."""
    parts, pauses, at = [], [], 0
    for length in phrases_s:
        tone = (np.sin(np.arange(int(length * rate)) / 3) * 8000).astype(np.int16)
        parts += [tone, np.zeros(int(pause_s * rate), np.int16)]
        at += len(tone)
        pauses.append((at, at + int(pause_s * rate)))
        at += int(pause_s * rate)
    return np.concatenate(parts), pauses


class StartWaitTest(unittest.TestCase):
    """Звук не начинается - в stderr один раз причина ожидания (#255)."""

    PLAYER = ("import sys, time; time.sleep({before}); print('start', flush=True); "
              "time.sleep({after}); print('end', flush=True); sys.stdin.read()")

    def play(self, before, after, waiting="# жду", stop_s=None):
        command = [sys.executable, "-c", self.PLAYER.format(before=before, after=after)]
        stop = threading.Event()
        if stop_s:
            threading.Timer(stop_s, stop.set).start()
        err = io.StringIO()
        with mock.patch.object(remote, "START_WAIT_S", 0.7), contextlib.redirect_stderr(err):
            stopped = remote.play_with(command, np.zeros(160, np.int16), 16000, "выход", stop, waiting=waiting)
        return stopped, err.getvalue()

    def test_said_once_and_then_played(self):
        self.assertEqual(self.play(before=1.5, after=0.1), (False, "# жду\n"))

    def test_started_sound_is_not_waiting(self):
        """Длинный ответ звучит дольше START_WAIT_S - это не ожидание."""
        self.assertEqual(self.play(before=0, after=1.2), (False, ""))

    def test_unknown_reason_is_silent(self):
        self.assertEqual(self.play(before=1.0, after=0, waiting=None), (False, ""))

    def test_interrupted_while_waiting(self):
        self.assertEqual(self.play(before=30, after=0, stop_s=1.0), (True, "# жду\n"))


class PiecesTest(unittest.TestCase):
    def test_cut_in_pauses_first_short(self):
        rate = 16000
        samples, pauses = speech_with_pauses(rate, [1.5, 2.0, 2.5, 1.0, 3.0, 2.0])
        pieces = remote.pieces(samples, rate)
        np.testing.assert_array_equal(np.concatenate(pieces), samples)  # ничего не потеряно
        self.assertLessEqual(len(pieces[0]), remote.FIRST_PIECE_S[1] * rate)
        self.assertGreater(len(pieces), 2)
        cut = 0
        for piece in pieces[:-1]:
            cut += len(piece)
            self.assertTrue(any(a <= cut <= b for a, b in pauses), f"разрез на {cut / rate:.2f} с - не в паузе")

    def test_short_answer_is_one_piece(self):
        samples = np.ones(16000, np.int16)
        self.assertEqual(len(remote.pieces(samples, 16000)), 1)


class TransportTest(unittest.TestCase):
    def test_high_rate_halved(self):
        samples, rate = remote.to_transport(np.zeros(48000, np.float32), 48000)
        self.assertEqual((len(samples), rate, samples.dtype), (24000, 24000, np.int16))

    def test_piper_rate_kept(self):
        tone = np.sin(np.arange(22050) / 10).astype(np.float32) * 0.5
        samples, rate = remote.to_transport(tone, 22050)
        self.assertEqual((len(samples), rate), (22050, 22050))
        self.assertAlmostEqual(int(samples.max()), int(0.5 * 32767), delta=40)


class DeliverTest(unittest.TestCase):
    """Помощник на той машине: свой bormo с тем же помощником, уже скопированный или копия."""

    def setUp(self):
        self.binary = b"helper-binary"
        self.digest = hashlib.sha256(self.binary).hexdigest()
        self.calls = []
        patches = [
            mock.patch.object(remote, "_remote_platform", return_value=("Linux", "x86_64")),
            mock.patch.object(remote, "_binary_for", return_value=self.binary),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def ssh(self, listing):
        def run(host, script, data=None):
            self.calls.append((script, data))
            if "sha256sum" in script and data is None:
                return listing
            return "/home/u/.cache/bormotograf/helper/bormotograf-x\n"
        return mock.patch.object(remote, "_ssh", side_effect=run)

    def test_installed_bormo_helper_used(self):
        installed = "/home/u/.local/share/uv/tools/bormotograf/lib/python3.13/site-packages/bormotograf_native/bormotograf"
        with self.ssh(f"{self.digest}  {installed}\n"):
            self.assertEqual(remote._deliver("laptop"), installed)
        self.assertEqual(len(self.calls), 1)  # ничего не копировали

    def test_other_version_copied(self):
        with self.ssh(f"{'0' * 64}  /old/bormotograf\n"):
            path = remote._deliver("laptop")
        self.assertEqual(path, "/home/u/.cache/bormotograf/helper/bormotograf-x")
        script, data = self.calls[-1]
        self.assertEqual(data, self.binary)
        self.assertIn(f"bormotograf-{self.digest[:16]}", script)


class PlatformTest(unittest.TestCase):
    def test_unknown_platform_reported(self):
        with mock.patch("bormotograf.system.native.path", return_value=None), self.assertRaises(SystemExit) as e:
            remote._binary_for("Darwin", "arm64")
        self.assertIn("Darwin", str(e.exception.code))

    def test_wheel_binary_of_installed_version(self):
        with mock.patch.object(remote, "version", return_value="0.13.0"), \
                mock.patch.object(remote, "_download_wheel_binary") as download, \
                mock.patch("bormotograf.core.models.home") as home:
            import tempfile
            from pathlib import Path

            with tempfile.TemporaryDirectory() as tmp:
                home.return_value = Path(tmp)
                target = Path(tmp) / "helpers" / "0.13.0-manylinux2014_aarch64" / "bormotograf"
                download.side_effect = lambda v, tag, path: (path.parent.mkdir(parents=True), path.write_bytes(b"x"))
                self.assertEqual(remote._binary_for("Linux", "aarch64"), b"x")
                download.assert_called_once_with("0.13.0", "manylinux2014_aarch64", target)


class ClockTest(unittest.TestCase):
    """Время фраз - по отметкам той машины: зависание сети его не сдвигает (#181, #224)."""

    def test_stall_does_not_shift_time(self):
        clock = remote._Clock()
        with mock.patch.object(remote.time, "time") as now:
            for i in range(50):  # ровно: блок приходит через 30 мс после отметки
                now.return_value = 1000.0 + i * 0.02 + 0.03
                clock.local(1000.0 + i * 0.02)
            now.return_value = 1003.0  # сеть зависла на 2 с, блок с отметкой 1001.0 пришёл только сейчас
            self.assertAlmostEqual(clock.local(1001.0), 1001.03, places=3)

    def test_clock_difference_kept(self):
        """Часы той машины на 5 с отстают: время переводится на эти часы."""
        clock = remote._Clock()
        with mock.patch.object(remote.time, "time", return_value=2005.01):
            self.assertAlmostEqual(clock.local(2000.0), 2005.01, places=3)


class RechunkTest(unittest.TestCase):
    def test_upsampled_frames_and_end_times(self):
        rechunk = remote._Rechunker(16000, 48000, 1440)
        out = list(rechunk(np.ones(320, np.float32), 10.0)) + list(rechunk(np.ones(320, np.float32), 10.02))
        self.assertEqual([len(f) for f, _ in out], [1440])  # 2 блока по 20 мс = 1920 сэмплов: один кадр
        self.assertAlmostEqual(out[0][1], 10.02 - 480 / 48000, places=6)
        np.testing.assert_allclose(out[0][0][3:], 1.0)  # после первого стыка с нулём - ровно

    def test_same_rate_passthrough(self):
        rechunk = remote._Rechunker(16000, 16000, 480)
        out = list(rechunk(np.arange(960, dtype=np.float32), 5.0))
        self.assertEqual(len(out), 2)
        self.assertEqual(out[1][1], 5.0)
        self.assertEqual(out[0][1], 5.0 - 480 / 16000)


@unittest.skipIf(sys.platform == "win32", "машина для --ssh - Linux")
class DeliverTogetherTest(unittest.TestCase):
    def test_two_copies_at_once(self):
        """Два процесса bormo копируют помощник на одну машину разом: оба доезжают целыми."""
        binary = os.urandom(1 << 20) * 8
        shell = ["sh", "-c", 'eval "$2"', "ssh"]  # вместо ssh - эта же машина: $1 - host, $2 - команда
        with tempfile.TemporaryDirectory() as tmp:
            env = {"HOME": tmp, "XDG_CACHE_HOME": f"{tmp}/cache", "XDG_DATA_HOME": f"{tmp}/data"}
            with mock.patch.dict(os.environ, env), mock.patch.object(remote, "SSH", shell), \
                    mock.patch.object(remote, "_remote_platform", return_value=("Linux", "x86_64")), \
                    mock.patch.object(remote, "_binary_for", return_value=binary):
                with ThreadPoolExecutor(4) as pool:
                    paths = set(pool.map(remote._deliver, ["laptop"] * 4))
                self.assertEqual(len(paths), 1)
                self.assertEqual(Path(paths.pop()).read_bytes(), binary)
            self.assertEqual(len(list(Path(tmp, "cache/bormotograf/helper").iterdir())), 1)
