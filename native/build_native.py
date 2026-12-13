"""Сборка пакета bormotograf-native: maturin, а затем помощник переезжает в пакет (#119).

maturin кладёт исполняемый файл (bindings = "bin") в каталог команд окружения,
а там bormo и bormotograf - команды самого bormotograf: помощник с именем
bormotograf затёр бы одну из них. Поэтому собранный пакет (.whl) переписывается:
`*.data/scripts/bormotograf[.exe]` -> `bormotograf_native/bormotograf[.exe]`,
RECORD - заново.

Обёртка над сборщиком maturin (PEP 517): ей собирают uv sync и uv build.
В выпуске (release.yml) maturin запускается сам (кросс-сборка, zig), и пакеты
переписывает `python build_native.py dist/*.whl`.
"""

import base64
import hashlib
import sys
import zipfile
from pathlib import Path

PACKAGE = "bormotograf_native"
NAMES = ("bormotograf", "bormotograf.exe")


def relocate(wheel):
    """Перенести помощник из каталога команд в пакет; True - перенесён, False - уже был там."""
    wheel = Path(wheel)
    with zipfile.ZipFile(wheel) as source:
        infos = source.infolist()
        files = {info.filename: source.read(info) for info in infos}
    moved = {}
    for name in files:
        parts = name.split("/")
        if len(parts) == 3 and parts[0].endswith(".data") and parts[1] == "scripts" and parts[2] in NAMES:
            moved[name] = f"{PACKAGE}/{parts[2]}"
    if not moved:
        if any(name.startswith(f"{PACKAGE}/") and name.split("/")[-1] in NAMES for name in files):
            return False
        raise SystemExit(f"{wheel.name}: нет помощника ни в каталоге команд, ни в {PACKAGE}/")
    record = next(name for name in files if name.endswith(".dist-info/RECORD"))
    rows = []
    tmp = wheel.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as target:
        for info in infos:
            if info.filename == record:
                continue
            data = files[info.filename]
            new = zipfile.ZipInfo(moved.get(info.filename, info.filename), info.date_time)
            new.external_attr = info.external_attr  # права: исполняемый файл остаётся исполняемым
            new.compress_type = zipfile.ZIP_DEFLATED
            target.writestr(new, data)
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            rows.append(f"{new.filename},sha256={digest},{len(data)}")
        rows.append(f"{record},,")
        info = zipfile.ZipInfo(record, infos[-1].date_time)
        info.external_attr = 0o644 << 16
        target.writestr(info, "\n".join(rows) + "\n", zipfile.ZIP_DEFLATED)
    tmp.replace(wheel)
    return True


# PEP 517: всё от maturin, кроме сборки пакета - она с переносом помощника
def __getattr__(name):
    import maturin

    return getattr(maturin, name)


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    import maturin

    name = maturin.build_wheel(wheel_directory, config_settings, metadata_directory)
    relocate(Path(wheel_directory) / name)
    return name


def build_editable(wheel_directory, config_settings=None, metadata_directory=None):
    """Для uv sync - обычный пакет: у редактируемого maturin положил бы ссылку на python/, а
    помощник - в site-packages, и пакет не нашёл бы его рядом с собой."""
    return build_wheel(wheel_directory, config_settings, metadata_directory)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # консоль раннера Windows - cp1252
    for path in sys.argv[1:]:
        print(f"{path}: помощник {'перенесён в пакет' if relocate(path) else 'уже в пакете'}")
