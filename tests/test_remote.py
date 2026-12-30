"""Другая машина (`--ssh`, #224): доставка помощника, часы двух машин, кадры её микрофона."""

import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

import numpy as np
from hubserver import HubServer

from bormotograf.core import fetch, helper
from bormotograf.system import remote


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


# Вместо ssh - эта же машина: последний параметр - команда; UNAME - какой системой назваться
SSH = """#!/bin/sh
for last; do :; done
case "$last" in *uname*) [ -z "$UNAME" ] || { echo "$UNAME"; exit; };; esac
eval "$last"
"""


@unittest.skipUnless(sys.platform.startswith("linux") and helper.path(), "подменный ssh - скрипт sh")
class DeliverTest(unittest.TestCase):
    """Помощник на той машине: у её bormo, скопированный раньше или копия (`bormotograf deliver`)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.binary = helper.required().read_bytes()
        self.ssh(SSH)
        patcher = mock.patch.dict(os.environ, {
            "PATH": f"{tmp.name}{os.pathsep}{os.environ['PATH']}", "BORMO_MODELS": f"{tmp.name}/models",
            "XDG_CACHE_HOME": f"{tmp.name}/cache", "XDG_DATA_HOME": f"{tmp.name}/data", "UNAME": ""})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("HF_HUB_OFFLINE", None)
        self.folder = self.root / "cache/bormotograf/helper"

    def ssh(self, script):
        path = self.root / "ssh"
        path.write_text(script, encoding="utf-8")
        path.chmod(0o755)

    def deliver(self):
        return Path(fetch.ask("deliver", "laptop")["helper"])

    def test_copied_once(self):
        path = self.deliver()
        self.assertEqual(path, self.folder / f"bormotograf-{hashlib.sha256(self.binary).hexdigest()[:16]}")
        self.assertEqual(path.read_bytes(), self.binary)
        self.assertTrue(os.access(path, os.X_OK))
        written = path.stat().st_mtime_ns
        self.assertEqual((self.deliver(), path.stat().st_mtime_ns), (path, written))

    def test_installed_bormo_helper_used(self):
        """Другая версия у bormo той машины - копия, та же - она."""
        installed = (self.root / "data/uv/tools/bormotograf/lib/python3.13/site-packages/bormotograf_native"
                     / "bormotograf")
        installed.parent.mkdir(parents=True)
        for content, expected in ((b"old", self.folder), (self.binary, installed.parent)):
            installed.write_bytes(content)
            installed.chmod(0o755)
            for copied in self.folder.glob("*"):
                copied.unlink()
            self.assertEqual(self.deliver().parent, expected)

    def test_previous_version_removed(self):
        self.folder.mkdir(parents=True)
        (self.folder / "bormotograf-0123456789abcdef").write_bytes(b"old")
        path = self.deliver()
        self.assertEqual(list(self.folder.iterdir()), [path])

    def test_copies_at_once(self):
        """Несколько процессов bormo копируют помощник на одну машину разом: доезжает целым."""
        with ThreadPoolExecutor(4) as pool:
            paths = set(pool.map(lambda _: self.deliver(), range(4)))
        self.assertEqual(len(paths), 1)
        self.assertEqual(paths.pop().read_bytes(), self.binary)
        self.assertEqual(len(list(self.folder.iterdir())), 1)

    def test_asked_once_per_process(self):
        with mock.patch.object(remote, "_helpers", {}), \
                mock.patch.object(remote.fetch, "ask", return_value={"helper": "/h"}) as ask:
            self.assertEqual([remote.helper("laptop"), remote.helper("laptop")], ["/h", "/h"])
        ask.assert_called_once_with("deliver", "laptop")

    def test_unreachable_machine(self):
        self.ssh("#!/bin/sh\necho 'ssh: connect to host laptop port 22: No route to host' >&2\nexit 255\n")
        with self.assertRaises(SystemExit) as e:
            self.deliver()
        self.assertEqual(str(e.exception),
                         "--ssh laptop: ssh: connect to host laptop port 22: No route to host (код 255)")

    def test_unknown_system(self):
        os.environ["UNAME"] = "Darwin arm64"
        with self.assertRaises(SystemExit) as e:
            self.deliver()
        self.assertIn("Darwin arm64", str(e.exception))

    def test_other_processor_from_pypi(self):
        """На той машине другой процессор: помощник этой же версии - из пакета с PyPI, скачанного один раз."""
        os.environ["UNAME"] = "Linux aarch64"
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as wheel:
            wheel.writestr("bormotograf_native/bormotograf", b"arm" * 1000)
        files, version = {"arm.whl": packed.getvalue()}, helper_version()
        with HubServer(files) as server, mock.patch.dict(os.environ, {"BORMOTOGRAF_PYPI": server.url}):
            files[f"pypi/bormotograf-native/{version}/json"] = json.dumps({"urls": [
                {"filename": f"x-{tag}.whl", "url": f"{server.url}/{name}",
                 "digests": {"sha256": hashlib.sha256(files["arm.whl"]).hexdigest()}}
                for tag, name in (("win_amd64", "none"), ("manylinux2014_aarch64", "arm.whl"))]}).encode()
            self.assertEqual(self.deliver().read_bytes(), b"arm" * 1000)
            self.deliver()
            self.assertEqual(server.requests.count("arm.whl"), 1)
        cached = self.root / "models/helpers"
        self.assertEqual([p.name for p in cached.rglob("*") if p.is_file()], ["bormotograf"])

    def test_no_such_package(self):
        os.environ["UNAME"] = "Linux aarch64"
        files = {f"pypi/bormotograf-native/{helper_version()}/json": b'{"urls": []}'}
        with HubServer(files) as server, mock.patch.dict(os.environ, {"BORMOTOGRAF_PYPI": server.url}), \
                self.assertRaises(SystemExit) as e:
            self.deliver()
        self.assertIn("на PyPI нет помощника", str(e.exception))


def helper_version():
    import subprocess

    return subprocess.run([str(helper.required()), "--version"], capture_output=True, text=True,
                          check=True).stdout.split()[1]


if __name__ == "__main__":
    unittest.main()
