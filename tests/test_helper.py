"""Где bormo ищет помощника bormotograf."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bormotograf.core import helper


class PathTest(unittest.TestCase):
    """Помощник лежит в пакете bormotograf_native, а не в каталоге команд (#119)."""

    def setUp(self):
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("BORMO_NATIVE", None)

    def package(self, executable):
        return mock.patch.dict(sys.modules, {"bormotograf_native": mock.Mock(EXECUTABLE=executable)})

    def test_in_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "bormotograf"
            exe.write_bytes(b"")
            with self.package(exe):
                self.assertEqual(helper.path(), exe)

    def test_package_without_executable(self):
        with tempfile.TemporaryDirectory() as tmp, self.package(Path(tmp) / "bormotograf"):
            self.assertIsNone(helper.path())

    def test_no_package(self):
        with mock.patch.dict(sys.modules, {"bormotograf_native": None}):  # import даст ImportError
            self.assertIsNone(helper.path())

    def test_override(self):
        os.environ["BORMO_NATIVE"] = "/dev/helper"
        self.assertEqual(helper.path(), Path("/dev/helper"))
        os.environ["BORMO_NATIVE"] = "off"
        self.assertIsNone(helper.path())
        with self.assertRaises(SystemExit) as error:
            helper.required()
        self.assertIn("bormotograf-native", str(error.exception))


if __name__ == "__main__":
    unittest.main()
