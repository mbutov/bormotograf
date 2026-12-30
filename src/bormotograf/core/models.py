"""Модели: их файлы, а недостающие - скачать; и служебный каталог bormo.

Откуда модели берутся, где лежат и чем проверяются - у помощника (native/bormotograf/src/models):

* модели с Hugging Face - в общем кэше HF (~/.cache/huggingface/hub, свой - HF_HOME или
  HF_HUB_CACHE); зеркало - HF_ENDPOINT, без сети - HF_HUB_OFFLINE=1;
* HF недоступен - из релизов на GitHub, в каталог bormotograf: BORMO_MODELS, иначе
  ~/.cache/bormotograf (Linux, macOS) или %LOCALAPPDATA%\\bormotograf (Windows). Там же модели,
  которых нет на HF, и служебные файлы.

Модели скачиваются при первом использовании или командой `bormo setup`.
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import fetch

# Распознавание: GigaAM (MIT), с пунктуацией. По умолчанию v4 - русский и
# английский, термины латиницей. v3 - только русский: на записях созвонов не
# выдумывает английских фраз и в слепых сравнениях чуть лучше, но термины пишет
# кириллицей. Выбор - --asr или BORMO_ASR.
ASR = ("ru-en", "ru")
DEFAULT_ASR = "ru-en"

# Голоса Piper для синтеза. Лицензия - по всей цепочке данных: свои записи голоса и записи голоса,
# от которого он дообучен (docs/COMMERCIAL_USE.md проекта Piper); irina и ruslan - некоммерческие.
VOICES = ("dmitri", "denis", "irina", "ruslan")
DEFAULT_VOICE = "dmitri"
# голоса Silero - одна модель на все (silero.py); здесь, чтобы разбор параметров не загружал синтез
SILERO_VOICES = ("xenia", "baya", "kseniya", "aidar", "eugene")

REPLACE_TRIES = 50  # write_json: попыток подменить файл, занятый читателем (Windows)
REPLACE_PAUSE_S = 0.01


def gigaam(name=None):
    """Файлы модели распознавания: encoder, decoder, joiner, tokens."""
    return fetch.model("asr", name or os.environ.get("BORMO_ASR") or DEFAULT_ASR)


def voice(name):
    """Файлы голоса Piper и его настройки: model, tokens, espeak, noise, noise_w, length."""
    return fetch.model("voice", name)


def vad():
    """Файл детектора речи Silero VAD (MIT)."""
    return fetch.model("vad")["model"]


def embedding():
    """Файл модели отпечатков голоса CAM++ из 3D-Speaker (Apache 2.0)."""
    return fetch.model("speakers")["model"]


def silero():
    """Файл голосов Silero."""
    return fetch.model("silero")["model"]


def stress(download=True):
    """Каталог модели ударений RUAccent (MIT, #240); None - её нет и скачать нельзя.

    download=False - только уже скачанная: say --dry-run не качает модели.
    """
    found = fetch.model("stress", *(() if download else ("cached",)))
    return found and found["folder"]


def listing():
    """Каталоги моделей home и hub и что из моделей с Hugging Face уже есть: models - kind, name, cached."""
    return fetch.model("list")


def write_json(path, data, private=False):
    """JSON целиком или никак: читатель не увидит файл пустым или недописанным.

    Пишем рядом и подменяем (os.replace). В Windows подмена не проходит, пока
    файл открыт читателем, - несколько коротких повторов, потом OSError.
    private - файл только для владельца (ключ доступа, отпечатки голосов):
    0600 с момента создания, а не после записи.
    """
    path = Path(path)
    # свой временный файл у каждого потока: state.json пишут и поток источника, и поток фраз
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600 if private else 0o666)
    with open(fd, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False)
    for attempt in range(REPLACE_TRIES):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == REPLACE_TRIES - 1:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(REPLACE_PAUSE_S)


def home():
    """Служебный каталог bormo; то же место знает помощник (models/place.rs)."""
    if os.environ.get("BORMO_MODELS"):
        path = Path(os.environ["BORMO_MODELS"])
    elif sys.platform == "win32":
        path = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "bormotograf"
    else:
        path = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "bormotograf"
    path.mkdir(parents=True, exist_ok=True)
    return path


def journals():
    """Каталог журналов звука (journal.py), только для владельца: в Linux - в памяти
    (XDG_RUNTIME_DIR), в Windows и macOS - во временном каталоге пользователя."""
    base = os.environ.get("XDG_RUNTIME_DIR")
    if base and Path(base).is_dir():
        path = Path(base) / "bormotograf" / "journal"
    else:
        user = os.environ.get("USER") or os.environ.get("USERNAME") or "user"
        parent = Path(tempfile.gettempdir()) / f"bormotograf-{user}"
        if sys.platform != "win32" and not _own_dir(parent):
            parent = home() / "runtime"  # имя в /tmp предсказуемо: каталог занял кто-то другой
        path = parent / "journal"
    path.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        os.chmod(path.parent, 0o700)
    return path


def _own_dir(path):
    """Каталог наш: создан сейчас или уже есть, настоящий (не ссылка) и принадлежит этому пользователю."""
    import stat

    try:
        os.mkdir(path, 0o700)
        return True
    except FileExistsError:
        info = os.lstat(path)
        return stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
    except OSError:
        return False


def pid_alive(pid):
    """Процесс с таким номером существует (сам номер мог достаться другому процессу)."""
    if sys.platform == "win32":
        import ctypes

        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        kernel.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel.CloseHandle(handle)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except OSError:  # чужой процесс - но он есть
        return True
    return True


def remove_tree(path, wait_s=5):
    """Удалить каталог; в Windows файлы отпускаются не сразу после выхода процесса."""
    import time

    deadline = time.time() + wait_s
    while True:
        shutil.rmtree(path, ignore_errors=True)
        if not Path(path).exists() or time.time() > deadline:
            return
        time.sleep(0.2)


def voices():
    """Отпечатки голосов - биометрия: только здесь, наружу не выводить."""
    path = home() / "voices"
    path.mkdir(exist_ok=True)
    if sys.platform != "win32":
        os.chmod(path, 0o700)  # при общедоступном домашнем каталоге отпечатки читали бы другие пользователи
    return path
