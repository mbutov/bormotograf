"""Файлы тестов: блок __main__ - в самом конце (#95, #157)."""

import re
import unittest
from pathlib import Path

MAIN = re.compile(r'^if __name__ == "__main__":\n    unittest\.main\(\)\n\Z', re.M)


class LayoutTest(unittest.TestCase):
    def test_main_block_last(self):
        """Иначе при запуске файла напрямую классы после блока не выполняются."""
        for path in sorted(Path(__file__).parent.glob("test_*.py")):
            text = path.read_text(encoding="utf-8")
            if "__main__" in text:
                self.assertRegex(text, MAIN, path.name)


if __name__ == "__main__":
    unittest.main()
