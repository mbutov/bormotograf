"""Пакеты brew, winget и npm из архивов готовой программы (#237).

    python packaging/packages.py АРХИВЫ КАТАЛОГ

АРХИВЫ - каталог с архивами одного выпуска и SHA256SUMS (native/archive.py).
В КАТАЛОГ пишутся:

* brew/bormotograf.rb - формула для репозитория mbutov/homebrew-tap;
* winget/mbutov.Bormotograf*.yaml - манифесты для microsoft/winget-pkgs;
* npm/ИМЯ - каталоги пакетов: программа под каждую систему и bormotograf,
  который выбирает из них нужную.

Программы во всех пакетах - те же файлы, что в архивах.
"""

import datetime
import json
import re
import shutil
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NPM = ROOT / "packaging" / "npm"
SITE = "https://mbutov.github.io/bormotograf/"
REPOSITORY = "https://github.com/mbutov/bormotograf"
NAME = "bormotograf"
SUMS = "SHA256SUMS"
SUMMARY = "Local Russian speech recognition and synthesis for people and AI agents"
WINGET = "mbutov.Bormotograf"
WINGET_SCHEMA = "1.12.0"
WINGET_MACHINES = {"x64": "windows-x86_64", "arm64": "windows-aarch64"}
PROGRAM_MODE = 0o755
# система в имени архива - пакет npm и его условия; программа macOS одна на оба процессора
NPM_SYSTEMS = {
    "linux-x86_64": ("linux-x64", {"os": ["linux"], "cpu": ["x64"], "libc": ["glibc"]}),
    "linux-aarch64": ("linux-arm64", {"os": ["linux"], "cpu": ["arm64"], "libc": ["glibc"]}),
    "macos": ("darwin", {"os": ["darwin"], "cpu": ["x64", "arm64"]}),
    "windows-x86_64": ("win32-x64", {"os": ["win32"], "cpu": ["x64"]}),
    "windows-aarch64": ("win32-arm64", {"os": ["win32"], "cpu": ["arm64"]}),
}
NPM_COMMON = {
    "license": "Apache-2.0", "homepage": SITE, "bugs": {"url": f"{REPOSITORY}/issues"},
    # по нему npm сверяет, из какого репозитория опубликован пакет
    "repository": {"type": "git", "url": f"git+{REPOSITORY}.git"},
    "publishConfig": {"access": "public"},
}


class Release:
    """Архивы одного выпуска: версия, суммы и адреса."""

    def __init__(self, folder):
        self.folder = Path(folder)
        lines = (self.folder / SUMS).read_text(encoding="utf-8").splitlines()
        sums = {name: digest for digest, name in (line.split("  ", 1) for line in lines)}
        self.files, versions = {}, set()
        for name in sums:
            version, system = re.fullmatch(rf"{NAME}-([0-9.]+)-(.+?)\.(?:tar\.gz|zip)", name).groups()
            versions.add(version)
            self.files[system] = name
        missing = set(NPM_SYSTEMS) - set(self.files)
        if missing or len(versions) != 1:
            raise SystemExit(f"{folder}: нужны архивы всех систем одной версии, нет {sorted(missing)}, "
                             f"версии {sorted(versions)}")
        (self.version,) = versions
        self.sums = {system: sums[name] for system, name in self.files.items()}

    def url(self, system):
        return f"{REPOSITORY}/releases/download/{self.version}/{self.files[system]}"

    def contents(self, system):
        """Файлы архива без общего каталога: имя - содержимое."""
        path = self.folder / self.files[system]
        if path.suffix == ".zip":
            with zipfile.ZipFile(path) as archive:
                found = {name: archive.read(name) for name in archive.namelist()}
        else:
            with tarfile.open(path) as archive:
                found = {info.name: archive.extractfile(info).read() for info in archive if info.isfile()}
        return {name.split("/", 1)[1]: data for name, data in found.items()}


def formula(release):
    """Формула Homebrew."""
    def source(system, indent):
        return f'{indent}url "{release.url(system)}"\n{indent}sha256 "{release.sums[system]}"\n'

    return f'''# Создана при выпуске {REPOSITORY} (packaging/packages.py), не править
class Bormotograf < Formula
  desc "{SUMMARY}"
  homepage "{SITE}"
  # из имени архива Linux Homebrew вычитал бы версию 86.64
  version "{release.version}"
  license "Apache-2.0"

  on_macos do
    on_arm do
{source("macos", "      ")}    end
    on_intel do
{source("macos", "      ")}    end
  end

  on_linux do
    on_arm do
{source("linux-aarch64", "      ")}    end
    on_intel do
{source("linux-x86_64", "      ")}    end
  end

  def install
    bin.install "bormo"
    prefix.install "THIRD-PARTY-LICENSES.md"
    (man1/"bormo.1").write Utils.safe_popen_read(bin/"bormo", "man", "--roff")
  end

  def caveats
    <<~EOS
      Модели, около 320 МБ:
        bormo setup
      Подключить к агентам (Claude Code, Codex и другим):
        bormo agents --install-skill
      После brew upgrade обновить подключённое:
        bormo agents --update
    EOS
  end

  test do
    assert_equal "{NAME} #{{version}}", shell_output("#{{bin}}/bormo --version").strip
  end
end
'''


def manifest(kind, release, fields):
    """Манифест winget: kind - его вид, fields - строки YAML."""
    schema = f"https://aka.ms/winget-manifest.{kind}.{WINGET_SCHEMA}.schema.json"
    return (f"# yaml-language-server: $schema={schema}\n\nPackageIdentifier: {WINGET}\n"
            f"PackageVersion: {release.version}\n{fields}ManifestType: {kind}\nManifestVersion: {WINGET_SCHEMA}\n")


def winget(release, date):
    """Манифесты winget: имя файла - содержимое; date - день выпуска."""
    installers = ""
    for machine, system in WINGET_MACHINES.items():
        folder = release.files[system].removesuffix(".zip")
        installers += (f"- Architecture: {machine}\n  InstallerUrl: {release.url(system)}\n"
                       f"  InstallerSha256: {release.sums[system].upper()}\n  NestedInstallerFiles:\n"
                       f"  - RelativeFilePath: {folder}\\bormo.exe\n    PortableCommandAlias: bormo\n")
    about = (f"Publisher: Maxim Butov\nPublisherUrl: https://github.com/mbutov\n"
             f"PublisherSupportUrl: {REPOSITORY}/issues\nPackageName: Bormotograf\nPackageUrl: {SITE}\n"
             f"License: Apache-2.0\nLicenseUrl: {REPOSITORY}/blob/{release.version}/LICENSE\n")
    english = (f"PackageLocale: en-US\n{about}ShortDescription: {SUMMARY}\nMoniker: bormo\n"
               "Tags:\n- cli\n- mcp\n- russian\n- speech-recognition\n- speech-to-text\n- text-to-speech\n- voice\n"
               f"ReleaseNotesUrl: {REPOSITORY}/releases/tag/{release.version}\n"
               "InstallationNotes: Run `bormo setup` to download the models (about 320 MB).\n")
    russian = (f"PackageLocale: ru-RU\n{about}"
               "ShortDescription: Локальное распознавание и синтез русской речи для людей и агентов\n"
               "InstallationNotes: Модели, около 320 МБ, скачивает команда `bormo setup`.\n")
    return {
        f"{WINGET}.yaml": manifest("version", release, "DefaultLocale: en-US\n"),
        f"{WINGET}.installer.yaml": manifest("installer", release, (
            "InstallerType: zip\nNestedInstallerType: portable\nCommands:\n- bormo\n"
            f"ReleaseDate: {date}\nInstallers:\n{installers}")),
        f"{WINGET}.locale.en-US.yaml": manifest("defaultLocale", release, english),
        f"{WINGET}.locale.ru-RU.yaml": manifest("locale", release, russian),
    }


def write_package(folder, description, files):
    """Каталог пакета npm: package.json и files (имя - содержимое)."""
    folder.mkdir(parents=True)
    text = json.dumps({**description, **NPM_COMMON}, ensure_ascii=False, indent=2) + "\n"
    (folder / "package.json").write_text(text, encoding="utf-8", newline="\n")
    for name, data in files.items():
        file = folder / name
        file.parent.mkdir(exist_ok=True)
        file.write_bytes(data)
        if name.startswith("bin/") or name in ("bormo", "bormo.exe"):
            file.chmod(PROGRAM_MODE)


def npm(release, target):
    """Пакеты npm: программы под системы и bormotograf, который их запускает."""
    names = {}
    for system, (name, limits) in NPM_SYSTEMS.items():
        files = release.contents(system)
        files = {file: files[file] for file in files if not file.startswith("skill/")}
        files["README.md"] = (f"# @{NAME}/{name}\n\nПрограмма `bormo` для одной системы.\n"
                              f"Ставить нужно пакет [{NAME}](https://www.npmjs.com/package/{NAME}).\n").encode()
        names[f"@{NAME}/{name}"] = release.version
        write_package(target / name, {"name": f"@{NAME}/{name}", "version": release.version,
                                      "description": f"Бормотограф (bormo): программа для {name}", **limits}, files)
    write_package(target / NAME, {
        "name": NAME, "version": release.version,
        "description": "Бормотограф (bormo): локальное распознавание и синтез русской речи для людей и агентов",
        "keywords": ["speech", "stt", "tts", "russian", "voice", "mcp", "agents"],
        "bin": {"bormo": "bin/bormo.js"}, "engines": {"node": ">=18"}, "optionalDependencies": names,
    }, {"bin/bormo.js": (NPM / "bormo.js").read_bytes(), "README.md": (NPM / "README.md").read_bytes(),
        "LICENSE": (ROOT / "LICENSE").read_bytes()})


def main(archives, target):
    release = Release(archives)
    target = Path(target)
    for name in ("brew", "winget", "npm"):
        shutil.rmtree(target / name, ignore_errors=True)
        (target / name).mkdir(parents=True)
    (target / "brew" / f"{NAME}.rb").write_text(formula(release), encoding="utf-8", newline="\n")
    for name, text in winget(release, datetime.datetime.now(datetime.UTC).date()).items():
        (target / "winget" / name).write_text(text, encoding="utf-8", newline="\n")
    npm(release, target / "npm")


if __name__ == "__main__":
    main(*sys.argv[1:])
