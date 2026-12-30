"""Служебные файлы не растут без предела: журналы и отпечатки голосов записей."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from bormotograf.client.server import trim
from bormotograf.voice import speakers


class CleanupTest(unittest.TestCase):
    def test_trim_keeps_whole_last_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "log"
            log.write_text("".join(f"строка {i}\n" for i in range(1000)), encoding="utf-8")
            trim(log, limit=100_000)
            self.assertEqual(log.read_text(encoding="utf-8").count("\n"), 1000)  # меньше порога - как есть
            trim(log, limit=1000, keep=200)
            lines = log.read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines[-1], "строка 999")
            self.assertTrue(all(line.startswith("строка ") for line in lines))
            self.assertLess(len(lines), 20)
            trim(Path(tmp) / "нет")  # нет файла - не ошибка

    def test_forget_old_records_keeps_reference(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict("os.environ", {"BORMO_MODELS": tmp}):
            voices = Path(tmp) / "voices"
            voices.mkdir()
            old = time.time() - 40 * 86400
            for name in ("reference.json", "старая.json", "новая.json"):
                (voices / name).write_text("{}", encoding="utf-8")
            for name in ("reference.json", "старая.json"):
                os.utime(voices / name, (old, old))
            speakers.forget_old_records()
            self.assertEqual(sorted(p.name for p in voices.iterdir()), ["reference.json", "новая.json"])

    @unittest.skipIf(os.name == "nt", "в Windows временный каталог пользователя свой")
    def test_journals_not_in_foreign_tmp_dir(self):
        """Без XDG_RUNTIME_DIR каталог журналов в /tmp берётся, только если он наш и не ссылка."""
        from bormotograf.core import models

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(tempfile, "gettempdir", return_value=tmp), \
                mock.patch.dict("os.environ", {"BORMO_MODELS": str(Path(tmp) / "home"), "USER": "я"}):
            os.environ.pop("XDG_RUNTIME_DIR", None)
            self.assertEqual(models.journals(), Path(tmp) / "bormotograf-я" / "journal")  # свой - годится
            self.assertTrue(models._own_dir(Path(tmp) / "bormotograf-я"))
            other = Path(tmp) / "чужое"
            other.mkdir()
            with mock.patch.dict("os.environ", {"USER": "он"}):
                (Path(tmp) / "bormotograf-он").symlink_to(other)  # подставленная ссылка
                self.assertEqual(models.journals(), Path(tmp) / "home" / "runtime" / "journal")
            self.assertEqual(list(other.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
