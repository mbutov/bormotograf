"""Лицензии чужого кода в помощнике: native/THIRD-PARTY-LICENSES.md (#232).

Помощник - один исполняемый файл, в нём статически собраны крейты Rust и
библиотеки на C: libopus (BSD-3-Clause) и LAME (LGPL). Тексты их лицензий
поставляются в пакете bormotograf-native (pyproject.toml, license-files).

    python native/third_party.py          # переписать файл
    python native/third_party.py --check  # файл устарел - код 1 (test.yml)

Список - по `cargo metadata` (Cargo.lock, все платформы), тексты - из исходников
крейтов в кэше cargo.
"""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

NATIVE = Path(__file__).resolve().parent
TARGET = NATIVE / "THIRD-PARTY-LICENSES.md"
LICENSE_NAMES = ("LICENSE", "LICENCE", "COPYING", "NOTICE", "UNLICENSE")
# библиотеки на C внутри крейтов: их лицензии лежат не в корне крейта
EMBEDDED = {"opusic-sys": ["opus/COPYING"], "mp3lame-sys": ["lame/COPYING", "lame/LICENSE"]}
HEADER = """# Лицензии чужого кода в помощнике bormotograf

Файл создан `native/third_party.py` по Cargo.lock, вручную не править.

Помощник собран статически из крейтов Rust, перечисленных ниже, и библиотек на C:

* libopus (крейт opusic-sys) - BSD-3-Clause;
* LAME (крейт mp3lame-sys) - LGPL. Исходники помощника открыты
  (https://github.com/mbutov/bormotograf, каталог native/): чтобы собрать его с
  другой версией LAME, замените крейт mp3lame-sys и соберите native/ командой
  `maturin build`.

## Крейты

"""


def packages():
    """Чужие пакеты рабочей области: [(имя, версия, лицензия, каталог)] по имени."""
    done = subprocess.run(["cargo", "metadata", "--format-version", "1", "--locked"], cwd=NATIVE,
                          capture_output=True, text=True, check=True)
    meta = json.loads(done.stdout)
    own = set(meta["workspace_members"])
    return sorted((p["name"], p["version"], p.get("license") or "не указана", Path(p["manifest_path"]).parent)
                  for p in meta["packages"] if p["id"] not in own)


def license_files(name, folder):
    """Файлы лицензий крейта и библиотек на C внутри него."""
    found = sorted(f for f in folder.iterdir() if f.is_file() and f.name.upper().startswith(LICENSE_NAMES))
    return found + [folder / extra for extra in EMBEDDED.get(name, []) if (folder / extra).is_file()]


def render():
    """Текст файла: список крейтов, затем каждый текст лицензии один раз со списком крейтов."""
    lines, texts = [], {}
    for name, version, spdx, folder in packages():
        files = license_files(name, folder)
        lines.append(f"* {name} {version} - {spdx}" + ("" if files else " (текста в крейте нет)"))
        for file in files:
            text = file.read_text(encoding="utf-8", errors="replace").strip()
            digest = hashlib.sha256(text.encode()).hexdigest()
            texts.setdefault(digest, (text, []))[1].append(f"{name} {version} ({file.relative_to(folder)})")
    parts = [HEADER, "\n".join(lines), "\n\n## Тексты лицензий\n"]
    for text, users in texts.values():
        parts.append(f"\n### {', '.join(users)}\n\n```text\n{text}\n```\n")
    return "".join(parts)


def main():
    text = render()
    if "--check" in sys.argv[1:]:
        if not TARGET.is_file() or TARGET.read_text(encoding="utf-8") != text:
            raise SystemExit(f"{TARGET.name} устарел: python native/third_party.py")
        return
    TARGET.write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
