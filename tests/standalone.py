"""Программа bormo без Python: каталог, как из распакованного архива (#237).

    python -m tests.standalone КАТАЛОГ

раскладывает её туда; `BORMO_BIN=КАТАЛОГ/bormo` - остальные тесты команд проверят её же.
"""

import shutil
import sys
from pathlib import Path

from bormotograf.core import helper

PROGRAM = "bormo.exe" if sys.platform == "win32" else "bormo"


def unpack(folder, has_library=True):
    """Разложить программу и библиотеку sherpa-onnx в folder; путь к программе."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    program = Path(shutil.copy2(helper.required(), folder / PROGRAM))
    if has_library:
        shutil.copytree(helper.library().parent, folder / "lib")
    return program


if __name__ == "__main__":
    print(unpack(sys.argv[1]))
