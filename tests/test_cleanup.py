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

    def test_truncated_download_is_error(self):
        """Связь оборвалась посреди файла: ошибка, а не обрезок на месте модели."""
        import contextlib
        import io
        import socket
        import threading

        from bormotograf.core import models

        srv = socket.create_server(("127.0.0.1", 0))

        def serve():
            conn, _ = srv.accept()
            conn.recv(65536)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n" + b"x" * 1000)
            conn.close()

        threading.Thread(target=serve, daemon=True).start()
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stderr(io.StringIO()):
            path = Path(tmp) / "model.onnx"
            with self.assertRaises(OSError):
                models._file(path, f"http://127.0.0.1:{srv.getsockname()[1]}/model.onnx")
            self.assertEqual(list(Path(tmp).iterdir()), [])  # ни модели, ни .part
        srv.close()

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

    def test_concurrent_model_download(self):
        import threading

        from bormotograf.core import models

        def download(url, target, sha256=None):
            time.sleep(0.1)
            Path(target).write_bytes(b"x" * 1000)

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(models, "download", download):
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
