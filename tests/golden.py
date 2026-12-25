"""Эталоны в tests/golden/: случаи по строке JSON, строки с # - пояснения.

Одни и те же эталоны проверяют и код (модульные тесты), и команду bormo
снаружи (test_blackbox): при переносе части bormo на другой язык эталон
остаётся тем же.
"""

import json
from pathlib import Path

FOLDER = Path(__file__).with_name("golden")


def cases(name):
    """Случаи эталона name (имя файла без .jsonl) по порядку: [dict]."""
    lines = (FOLDER / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip() and not line.startswith("#")]
