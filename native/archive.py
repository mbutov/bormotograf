"""Архивы готовой программы bormo для выпуска на GitHub (#237).

    python native/archive.py КАТАЛОГ dist/bormotograf_native-*.whl

Программа - из пакета помощника: та же, что ставится с Python. Архив - каталог
bormotograf-ВЕРСИЯ-СИСТЕМА с программой, лицензиями и скиллом: им `bormo update`
заменяет более новый скилл при откате. Суммы архивов - в SHA256SUMS.
Имена архивов знает и native/bormotograf/src/command/update/archive.rs.
"""

import hashlib
import io
import sys
import tarfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# часть тега пакета .whl - система в имени архива
SYSTEMS = {"manylinux2014_x86_64": "linux-x86_64", "manylinux2014_aarch64": "linux-aarch64",
           "macosx_10_12_universal2": "macos", "win_amd64": "windows-x86_64", "win_arm64": "windows-aarch64"}
PROGRAM_MODE, FILE_MODE = 0o755, 0o644
SUMS = "SHA256SUMS"


def contents(program, licenses):
    """Файлы архива: имя - содержимое."""
    return {"LICENSE": (ROOT / "LICENSE").read_bytes(), "THIRD-PARTY-LICENSES.md": licenses,
            "skill/SKILL.md": (ROOT / "skills" / "bormo" / "SKILL.md").read_bytes(), "bormo": program}


def pack(target, system, version, files):
    """Записать архив для системы system в каталог target; путь к нему."""
    folder = f"bormotograf-{version}-{system}"
    if system.startswith("windows"):
        path = Path(target, f"{folder}.zip")
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in files.items():
                archive.writestr(f"{folder}/{'bormo.exe' if name == 'bormo' else name}", data)
        return path
    path = Path(target, f"{folder}.tar.gz")
    with tarfile.open(path, "w:gz", format=tarfile.GNU_FORMAT) as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(f"{folder}/{name}")
            info.size, info.mtime = len(data), int(time.time())
            info.mode = PROGRAM_MODE if name == "bormo" else FILE_MODE
            archive.addfile(info, io.BytesIO(data))
    return path


def write_sums(target):
    """Суммы всех архивов каталога target, как их пишет sha256sum."""
    archives = sorted(path for path in Path(target).iterdir() if path.name != SUMS)
    lines = [f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n" for path in archives]
    Path(target, SUMS).write_text("".join(lines), encoding="utf-8", newline="\n")


def from_wheel(wheel, target):
    """Архив из пакета помощника wheel."""
    _, version, _, _, tag = Path(wheel).name.removesuffix(".whl").split("-", 4)
    systems = [SYSTEMS[part] for part in tag.split(".") if part in SYSTEMS]
    if not systems:
        raise SystemExit(f"{wheel}: неизвестная система {tag}")
    with zipfile.ZipFile(wheel) as source:
        names = source.namelist()
        program = next(name for name in names if name.startswith("bormotograf_native/bormotograf"))
        licenses = next(name for name in names if name.endswith("/THIRD-PARTY-LICENSES.md"))
        return pack(target, systems[0], version, contents(source.read(program), source.read(licenses)))


def main(target, *wheels):
    sys.stdout.reconfigure(encoding="utf-8")
    Path(target).mkdir(parents=True, exist_ok=True)
    for wheel in wheels:
        print(from_wheel(wheel, target))
    write_sums(target)


if __name__ == "__main__":
    main(*sys.argv[1:])
