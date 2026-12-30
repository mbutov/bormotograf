"""Где лежат журналы звука."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bormotograf.core import models


class CleanupTest(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "в Windows временный каталог пользователя свой")
    def test_journals_not_in_foreign_tmp_dir(self):
        """Без XDG_RUNTIME_DIR каталог журналов в /tmp берётся, только если он наш и не ссылка."""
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
