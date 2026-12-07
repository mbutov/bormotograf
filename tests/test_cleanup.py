"""Служебные файлы не растут без предела: журналы и отпечатки голосов записей."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from bormotograf import speakers
from bormotograf.server import trim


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

    def test_concurrent_model_download(self):
        import threading

        from bormotograf import models

        def download(url, target):
            time.sleep(0.1)
            Path(target).write_bytes(b"x" * 1000)

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(models, "_download", download):
            path = Path(tmp) / "model.onnx"
            threads = [threading.Thread(target=models._file, args=(path, "url")) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["model.onnx"])  # без .part
            self.assertEqual(path.stat().st_size, 1000)


if __name__ == "__main__":
    unittest.main()
