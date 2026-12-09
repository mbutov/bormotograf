"""Модели: где лежат и откуда скачиваются.

* Модели с Hugging Face - в общем кэше HF (~/.cache/huggingface/hub, свой -
  HF_HOME или HF_HUB_CACHE): их не скачивают заново другие программы с тем же
  кэшем, а Бормотограф - их. Версии закреплены коммитом репозитория.
  Зеркало HF - HF_ENDPOINT, без сети - HF_HUB_OFFLINE=1.
* Если HF недоступен, модель скачивается из релизов sherpa-onnx на GitHub в
  каталог bormotograf: BORMO_MODELS, иначе ~/.cache/bormotograf (Linux, macOS)
  или %LOCALAPPDATA%\\bormotograf (Windows). Там же модели, которых нет на HF в
  нужной версии (детектор речи, Silero), и служебные файлы.
* Модели, скачанные прежними версиями в каталог bormotograf, при первом
  обращении переносятся в кэш HF: совпавшие по хешу файлы перекладываются,
  скачиваются только недостающие.

Модели скачиваются при первом использовании или командой `bormo setup`.
"""

import os
import shutil
import sys
import tarfile
import tempfile
import threading
import urllib.request
from collections import namedtuple
from pathlib import Path

RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
DOWNLOAD_TIMEOUT_S = 60  # столько ждать ответа и очередного куска: зависшее соединение не держит команду вечно

# Модель на Hugging Face: репозиторий, коммит, нужные файлы; name - каталог или
# файл в релизе sherpa-onnx на GitHub (запасной источник и прежнее место),
# release - раздел релизов.
HfModel = namedtuple("HfModel", "name repo revision files release")
GIGAAM_FILES = ["encoder.int8.onnx", "decoder.onnx", "joiner.onnx", "tokens.txt", "LICENSE", "README.md"]

# Распознавание: GigaAM (MIT), с пунктуацией. По умолчанию v4 - русский и
# английский, термины латиницей. v3 - только русский: на записях созвонов не
# выдумывает английских фраз и в слепых сравнениях чуть лучше, но термины пишет
# кириллицей. Выбор - --asr или BORMO_ASR.
ASR = {
    "ru-en": HfModel("sherpa-onnx-nemo-transducer-punct-giga-am-v4-ru-en-2026-11-28",
                     "csukuangfj/sherpa-onnx-nemo-transducer-punct-giga-am-v4-ru-en-2026-11-28",
                     "963201ca6ea635f0c37efa8b1d1ab62f9b47cdb1", GIGAAM_FILES, "asr-models"),
    "ru": HfModel("sherpa-onnx-nemo-transducer-punct-giga-am-v3-russian-2025-12-16",
                  "csukuangfj/sherpa-onnx-nemo-transducer-punct-giga-am-v3-russian-2025-12-16",
                  "a6039be7cee829a9044a69ac0ebaf1c191217c97", GIGAAM_FILES, "asr-models"),
}
DEFAULT_ASR = "ru-en"
# Детектор речи Silero VAD (MIT): отсев шума и нарезка длинных записей. Этой
# версии (из релизов sherpa-onnx) на HF нет, пороги подобраны под неё.
VAD = "silero_vad.onnx"

# Разметка по говорящим: отпечатки голоса CAM++ из 3D-Speaker (Apache 2.0).
# "recongition" - так называется раздел релизов sherpa-onnx.
EMBEDDING = HfModel("3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx",
                    "csukuangfj/speaker-embedding-models", "a8055d6daef723a6a4ecf4de233708575bf4994f",
                    ["3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"], "speaker-recongition-models")


def _piper(name, revision):
    onnx = f"ru_RU-{name}-medium.onnx"
    return HfModel(f"vits-piper-ru_RU-{name}-medium", f"csukuangfj/vits-piper-ru_RU-{name}-medium", revision,
                   [onnx, f"{onnx}.json", "tokens.txt", "MODEL_CARD", "espeak-ng-data/**"], "tts-models")


# Голоса Piper для синтеза. Лицензия - по данным, на которых обучен голос.
VOICES = {
    "dmitri": (_piper("dmitri", "51cc3e9ea521e33ef3771f11e02b29ecb42a91f1"), "мужской, данные CC0"),
    "denis": (_piper("denis", "1e2f78fc13100abc60bf56264dc2ee254b4c5f8e"), "мужской, данные CC0"),
    "irina": (_piper("irina", "b095bed45c39813266edf14ffa2bade5ebfc929c"), "женский, лицензия данных неизвестна"),
    "ruslan": (_piper("ruslan", "22c226825c24319e30cbf8a3844a240b9f6b1951"), "мужской, CC BY-NC-SA - только некоммерческое"),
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
    with urllib.request.urlopen(url, timeout=DOWNLOAD_TIMEOUT_S) as src, open(target, "wb") as out:
        total = int(src.headers.get("Content-Length") or 0)
        done = 0
        while chunk := src.read(1 << 20):
            out.write(chunk)
            done += len(chunk)
            if total:
                print(f"\r  {done >> 20} / {total >> 20} МБ", end="", file=sys.stderr, flush=True)
        print(file=sys.stderr)
    if total and done != total:  # связь оборвалась: http.client отдаёт короткий ответ без ошибки
        raise OSError(f"загрузка {url} оборвалась: получено {done} из {total} байт")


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


def hf_cache():
    from huggingface_hub import constants

    return Path(constants.HF_HUB_CACHE)


def _cached(model):
    """Каталог модели в кэше HF, если все нужные файлы на месте, иначе None."""
    from huggingface_hub import snapshot_download
    from huggingface_hub.errors import LocalEntryNotFoundError

    try:
        path = Path(snapshot_download(model.repo, revision=model.revision, allow_patterns=model.files,
                                      cache_dir=hf_cache(), local_files_only=True))
    except (LocalEntryNotFoundError, OSError, ValueError):
        return None
    return path if complete(path, model) else None


def complete(path, model):
    """Все нужные файлы модели на месте (шаблоны вроде espeak-ng-data/** - хотя бы каталог)."""
    if path.is_file():
        return path.name == model.name
    for f in model.files:
        if f.endswith("/**"):
            if not (path / f[:-3]).is_dir():
                return False
        elif not (path / f).is_file():
            return False
    return True


def _git_blob_sha1(data):
    import hashlib

    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _sha256(path):
    import hashlib

    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def import_legacy(model, legacy, remote=None):
    """Переложить файлы модели из прежнего каталога в кэш HF без скачивания.

    Берутся только файлы, совпавшие по хешу с репозиторием (LFS - sha256,
    прочие - git blob sha1); раскладка - как у huggingface_hub: blobs/<etag> и
    ссылка из snapshots/<коммит>/<путь>, без поддержки ссылок (Windows) - сам
    файл в snapshots. Файл не перемещается, а связывается жёсткой ссылкой (на
    другом диске - копируется): прежний каталог цел, пока модель не собрана в
    кэше целиком. remote - список RepoFile (для проверки без сети).
    Возвращает число перенесённых файлов.
    """
    from huggingface_hub import HfApi
    from huggingface_hub.file_download import are_symlinks_supported, repo_folder_name
    from huggingface_hub.utils import filter_repo_objects

    if remote is None:
        remote = [f for f in HfApi().list_repo_tree(model.repo, revision=model.revision, recursive=True)
                  if hasattr(f, "blob_id")]
    remote = list(filter_repo_objects(remote, allow_patterns=model.files, key=lambda f: f.path))
    cache = hf_cache() / repo_folder_name(repo_id=model.repo, repo_type="model")
    links = are_symlinks_supported(hf_cache())
    moved = 0
    for item in remote:
        local = legacy if legacy.is_file() else legacy / item.path
        if legacy.is_file() and item.path != legacy.name or not local.is_file():
            continue
        if item.lfs:
            etag, same = item.lfs.sha256, local.stat().st_size == item.size and _sha256(local) == item.lfs.sha256
        else:
            etag, same = item.blob_id, _git_blob_sha1(local.read_bytes()) == item.blob_id
        if not same:
            continue
        pointer = cache / "snapshots" / model.revision / item.path
        if pointer.exists():
            continue
        pointer.parent.mkdir(parents=True, exist_ok=True)
        try:
            if links:
                blob = cache / "blobs" / etag
                blob.parent.mkdir(parents=True, exist_ok=True)
                if not blob.exists():
                    _link_or_copy(local, blob)
                os.symlink(os.path.relpath(blob, pointer.parent), pointer)
            else:
                _link_or_copy(local, pointer)
        except FileExistsError:  # переносит другой процесс
            continue
        moved += 1
    return moved


def _link_or_copy(source, target):
    tmp = target.with_name(f"{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        os.link(source, tmp)
    except OSError:
        shutil.copyfile(source, tmp)
    try:
        if target.exists():
            raise FileExistsError(target)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


HF_RETRY_S = 3600  # HF не ответил - час не пробовать, брать модели из каталога bormotograf


def _hf_down_marker():
    return home() / "hf-unavailable"


def _from_hf(model):
    """Модель из кэша HF; прежний каталог - перенести, недостающее - скачать.

    None - HF недоступен и модели в кэше нет.
    """
    import time

    path = _cached(model)
    if path:
        return path
    legacy = home() / model.name
    marker = _hf_down_marker()
    try:
        if time.time() - marker.stat().st_mtime < HF_RETRY_S and complete(legacy, model):
            return None
    except OSError:
        pass
    from huggingface_hub import constants, snapshot_download

    if constants.HF_HUB_OFFLINE:  # HF_HUB_OFFLINE=1 - только то, что уже скачано
        return None
    try:
        # недоступный HF библиотека переспрашивает с паузами полминуты - сначала быстрый запрос
        url = f"{constants.ENDPOINT}/api/models/{model.repo}/revision/{model.revision}"
        urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=10).close()
        if legacy.exists():
            moved = import_legacy(model, legacy)
            print(f"# {model.name}: в кэш Hugging Face перенесено файлов - {moved}", file=sys.stderr, flush=True)
        else:
            print(f"скачиваю {model.repo} с Hugging Face", file=sys.stderr, flush=True)
        path = Path(snapshot_download(model.repo, revision=model.revision, allow_patterns=model.files,
                                      cache_dir=hf_cache()))
    except Exception as e:  # нет сети, HF закрыт или недоступен - запасной источник
        print(f"# Hugging Face недоступен: {type(e).__name__}: {str(e)[:200]}", file=sys.stderr, flush=True)
        try:
            marker.touch()
        except OSError:
            pass
        return None
    marker.unlink(missing_ok=True)
    if legacy.is_dir():
        shutil.rmtree(legacy, ignore_errors=True)
    elif legacy.exists():
        legacy.unlink(missing_ok=True)
    return path


def _model_dir(model):
    path = _from_hf(model)
    if path:
        return path
    legacy = home() / model.name
    if legacy.is_dir() and not complete(legacy, model):
        shutil.rmtree(legacy, ignore_errors=True)  # недокачанный - заново
    return _archive(model.release, model.name)  # каталог bormotograf, как раньше


def gigaam(name=None):
    name = name or os.environ.get("BORMO_ASR") or DEFAULT_ASR
    if name not in ASR:
        raise SystemExit(f"нет модели распознавания {name}, есть: {', '.join(ASR)}")
    return _model_dir(ASR[name])


def vad():
    return _file(home() / VAD, f"{RELEASES}/asr-models/{VAD}")


def voice(name):
    if name not in VOICES:
        raise SystemExit(f"нет голоса {name}, есть: {', '.join(VOICES)}")
    return _model_dir(VOICES[name][0])


def embedding():
    path = _from_hf(EMBEDDING)
    if path:
        return path / EMBEDDING.name
    return _file(home() / EMBEDDING.name, f"{RELEASES}/{EMBEDDING.release}/{EMBEDDING.name}")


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
