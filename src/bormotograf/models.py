"""Модели: где лежат и откуда скачиваются.

Каталог моделей - BORMO_MODELS, иначе кэш пользователя: ~/.cache/bormotograf
(Linux, macOS) или %LOCALAPPDATA%\\bormotograf (Windows). Модели скачиваются при
первом использовании или командой `bormo setup`.
"""

import os
import sys
import tarfile
import tempfile
import threading
import urllib.request
from pathlib import Path

RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download"

# Распознавание: GigaAM (MIT), с пунктуацией. По умолчанию v4 - русский и
# английский, термины латиницей. v3 - только русский: на записях созвонов не
# выдумывает английских фраз и в слепых сравнениях чуть лучше, но термины пишет
# кириллицей. Выбор - --asr или BORMO_ASR.
ASR = {
    "ru-en": "sherpa-onnx-nemo-transducer-punct-giga-am-v4-ru-en-2026-11-28",
    "ru": "sherpa-onnx-nemo-transducer-punct-giga-am-v3-russian-2025-12-16",
}
DEFAULT_ASR = "ru-en"
# Детектор речи Silero VAD (MIT): отсев шума и нарезка длинных записей.
VAD = "silero_vad.onnx"

# Разметка по говорящим: отпечатки голоса CAM++ из 3D-Speaker (Apache 2.0).
EMBEDDING = "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"

# Голоса Piper для синтеза. Лицензия - по данным, на которых обучен голос.
VOICES = {
    "dmitri": ("vits-piper-ru_RU-dmitri-medium", "мужской, данные CC0"),
    "denis": ("vits-piper-ru_RU-denis-medium", "мужской, данные CC0"),
    "irina": ("vits-piper-ru_RU-irina-medium", "женский, лицензия данных неизвестна"),
    "ruslan": ("vits-piper-ru_RU-ruslan-medium", "мужской, CC BY-NC-SA - только некоммерческое"),
}
DEFAULT_VOICE = "dmitri"


def home():
    if os.environ.get("BORMO_MODELS"):
        path = Path(os.environ["BORMO_MODELS"])
    elif sys.platform == "win32":
        path = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "bormotograf"
    else:
        path = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "bormotograf"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _download(url, target):
    print(f"скачиваю {url}", file=sys.stderr, flush=True)
    with urllib.request.urlopen(url) as src, open(target, "wb") as out:
        total = int(src.headers.get("Content-Length") or 0)
        done = 0
        while chunk := src.read(1 << 20):
            out.write(chunk)
            done += len(chunk)
            if total:
                print(f"\r  {done >> 20} / {total >> 20} МБ", end="", file=sys.stderr, flush=True)
        print(file=sys.stderr)


def _archive(release, name):
    """Каталог модели из архива релиза sherpa-onnx, скачивает при отсутствии."""
    path = home() / name
    if path.is_dir():
        return path
    with tempfile.TemporaryDirectory(dir=home()) as tmp:
        archive = Path(tmp) / f"{name}.tar.bz2"
        _download(f"{RELEASES}/{release}/{name}.tar.bz2", archive)
        with tarfile.open(archive) as tar:
            tar.extractall(tmp, filter="data")
        try:
            (Path(tmp) / name).rename(path)
        except OSError:  # другой процесс скачал ту же модель раньше
            if not path.is_dir():
                raise
    return path


def _file(path, url):
    """Одиночный файл модели: свой временный файл у каждого процесса, подмена целиком."""
    if not path.is_file():
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.part")
        try:
            _download(url, tmp)
            try:
                os.replace(tmp, path)
            except OSError:  # Windows: файл другого процесса уже на месте и открыт
                if not path.is_file():
                    raise
        finally:
            tmp.unlink(missing_ok=True)
    return path


def gigaam(name=None):
    name = name or os.environ.get("BORMO_ASR") or DEFAULT_ASR
    if name not in ASR:
        raise SystemExit(f"нет модели распознавания {name}, есть: {', '.join(ASR)}")
    return _archive("asr-models", ASR[name])


def vad():
    return _file(home() / VAD, f"{RELEASES}/asr-models/{VAD}")


def voice(name):
    if name not in VOICES:
        raise SystemExit(f"нет голоса {name}, есть: {', '.join(VOICES)}")
    return _archive("tts-models", VOICES[name][0])


def embedding():
    # "recongition" - так называется релиз в sherpa-onnx
    return _file(home() / EMBEDDING, f"{RELEASES}/speaker-recongition-models/{EMBEDDING}")


def voices():
    """Отпечатки голосов - биометрия: только здесь, наружу не выводить."""
    path = home() / "voices"
    path.mkdir(exist_ok=True)
    return path
