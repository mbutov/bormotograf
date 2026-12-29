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

import contextlib
import json
import os
import shutil
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request
from collections import namedtuple
from pathlib import Path

RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
DOWNLOAD_TIMEOUT_S = 60  # столько ждать ответа и очередного куска: зависшее соединение не держит команду вечно

# Модель на Hugging Face: репозиторий, коммит, нужные файлы; name - каталог или
# файл в релизе sherpa-onnx на GitHub (запасной источник и прежнее место),
# release - раздел релизов.
HfModel = namedtuple("HfModel", "name repo revision files release")

# sha256 файлов, которые качаются не с Hugging Face (у него свои хеши): релизы sherpa-onnx и голоса
# Piper 1.5 на GitHub (запасной источник) и Silero. Подменённый или перезалитый файл - ошибка, а не молча другая модель:
# Silero TTS - pickle, загрузка подменённого - выполнение чужого кода.
SHA256 = {
    "silero_vad.onnx": "9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6",
    "silero-v5_5_ru.pt": "50081637b602126ee06cb3bc8a744d25651d2da149ee8864b9a379bfdd934437",
    "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx":
        "53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b",
    "sherpa-onnx-nemo-transducer-punct-giga-am-v4-ru-en-2026-11-28.tar.bz2":
        "e4221f872c942dd8b552df3c855eb7a7a01ab11893a0aceae7578bef2b5b2b23",
    "sherpa-onnx-nemo-transducer-punct-giga-am-v3-russian-2025-12-16.tar.bz2":
        "f9620a0099019c6afcee26525ef9ed3297fa50dd5691c1902af0c948fc1a470b",
    "vits-piper-ru_RU-irina-medium.tar.bz2": "1fc0f54e5e084fe287c07909f2f6e0ba6d857864cf800e3ab80286a4e8233008",
    "vits-piper-ru_RU-ruslan-medium.tar.bz2": "0690b1cad01f86e8db9ba988af24898bdc1af774e23cb2e46b9c730269b6fd83",
    "espeak-ng-data.tar.bz2": "4135ccf82e1f40613491c0874d4945ae9e9c7840933d8e25a6f9e003d9ebf533",
    # голоса Piper 1.5 (модель сверяет PIPER_SHA256)
    "ru_RU-dmitri-medium.onnx.json": "c3741c9c1558fc38e902fd80d39155c32a7d019d7d17e3a43eac66b7bd3fbe09",
    "ru_RU-dmitri-medium.MODEL_CARD": "4da875aca6642bd96f0327705e874cbbcc44bc1790ee1d08b3fc0eb266523e5d",
    "ru_RU-denis-medium.onnx.json": "5891b94580ae739a8cdc5d17591db6800333f85164d13599aca893883d99b9eb",
    "ru_RU-denis-medium.MODEL_CARD": "917110d5056810771fd3daea2644bbadf1341816b7631f2043b33be245903432",
}

# Каталоги по шаблону "каталог/**": модель готова, только если в нём есть эти файлы, а не просто каталог
# (загрузку могли прервать на середине каталога).
REQUIRED_IN = {"espeak-ng-data": ("phondata", "phonindex", "phontab", "intonations", "ru_dict", "en_dict",
                                  "lang", "voices")}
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


# Ударения для Silero: RUAccent 2 (MIT), тир small - омографы и ударения обычных слов (#240).
# Только с HF: запасного источника нет, без модели Silero ставит ударения сам.
STRESS = HfModel("ruaccent-accentuator-v2", "ruaccent/accentuator-v2", "570b67d7dd5f76feeccaee992aada4b3cd7aac3a",
                 [*(f"homograph_small/{f}" for f in ("cands.json", "ctx_multi.onnx", "majority.json", "meta.json",
                                                     "morph_pick.json.gz", "morphdict.json.gz", "var_table.npy",
                                                     "variants.json", "tokenizer/tokenizer.json",
                                                     "tokenizer/tokenizer_config.json")),
                  "stress_small/meta.json", "stress_small/model.onnx", "stress_patch.json.gz"], None)

REPLACE_TRIES = 50  # write_json: попыток подменить файл, занятый читателем (Windows)
REPLACE_PAUSE_S = 0.01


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


def _piper(name, revision):
    """Голос Piper в сборке sherpa-onnx (до 2026 года): дообучен от lessac."""
    onnx = f"ru_RU-{name}-medium.onnx"
    return HfModel(f"vits-piper-ru_RU-{name}-medium", f"csukuangfj/vits-piper-ru_RU-{name}-medium", revision,
                   [onnx, f"{onnx}.json", "tokens.txt", "MODEL_CARD", "espeak-ng-data/**"], "tts-models")


# Голоса Piper 1.5, переобученные без lessac (его записи не разрешают коммерческое использование):
# из репозитория голосов Piper, в формат sherpa-onnx переводятся при первой загрузке (piper_files).
# Запасной источник - те же файлы в релизе проекта на GitHub (MODEL_CARD с именем голоса).
PIPER_REPO, PIPER_REVISION = "rhasspy/piper-voices", "3aa81dc90fa03bbac332095ba85e1f705d495d13"
VOICES_RELEASE = "https://github.com/mbutov/bormotograf/releases/download/voices-piper15"
PIPER_SHA256 = {
    "dmitri": "9ed9941bac7373f2ec1be36627e0e71a349a59ca5522d4363fd50701db05193a",
    "denis": "879bc365cb14d1380e3f5ed6044162ccf54c99f6161871569b7f830aec3ce841",
}


def _piper15(name):
    folder = f"ru/ru_RU/{name}/medium"
    onnx = f"{folder}/ru_RU-{name}-medium.onnx"
    return HfModel(f"piper-ru_RU-{name}-medium", PIPER_REPO, PIPER_REVISION,
                   [onnx, f"{onnx}.json", f"{folder}/MODEL_CARD"], None)


# Словарь произношения espeak-ng для голосов Piper 1.5 (GPL-3.0): из сборки sherpa-onnx,
# запасной источник - архив в релизах sherpa-onnx, такой же.
ESPEAK = HfModel("piper-espeak-ng-data", "csukuangfj/vits-piper-ru_RU-dmitri-medium",
                 "51cc3e9ea521e33ef3771f11e02b29ecb42a91f1", ["espeak-ng-data/**"], "tts-models")

# Голоса Piper для синтеза. Лицензия - по всей цепочке данных: свои записи голоса и записи голоса,
# от которого он дообучен (docs/COMMERCIAL_USE.md проекта Piper).
VOICES = {
    "dmitri": (_piper15("dmitri"), "мужской, данные CC0, основа - Hi-Fi TTS (CC BY 4.0, нужна ссылка)"),
    "denis": (_piper15("denis"), "мужской, вся цепочка CC0"),
    "irina": (_piper("irina", "b095bed45c39813266edf14ffa2bade5ebfc929c"),
              "женский, лицензия данных неизвестна, основа lessac - только некоммерческое"),
    "ruslan": (_piper("ruslan", "22c226825c24319e30cbf8a3844a240b9f6b1951"),
               "мужской, CC BY-NC-SA, основа lessac - только некоммерческое"),
}
DEFAULT_VOICE = "dmitri"
# голоса Silero - одна модель на все (tts.py); здесь, чтобы разбор параметров не загружал синтез
SILERO_VOICES = ("xenia", "baya", "kseniya", "aidar", "eugene")
VoiceFiles = namedtuple("VoiceFiles", "model tokens data_dir inference")


def home():
    if os.environ.get("BORMO_MODELS"):
        path = Path(os.environ["BORMO_MODELS"])
    elif sys.platform == "win32":
        path = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "bormotograf"
    else:
        path = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "bormotograf"
    path.mkdir(parents=True, exist_ok=True)
    return path


def offline():
    """HF_HUB_OFFLINE=1: не обращаться к сети ни за чем, брать только скачанное."""
    from huggingface_hub import constants

    return bool(constants.HF_HUB_OFFLINE)


def urlopen(url, timeout):
    """urllib с проверкой сертификата средствами ОС (truststore), как у huggingface_hub.

    Python в Windows берёт только корни, уже лежащие в хранилище системы, а Windows докачивает
    недостающие при первой проверке своими средствами: на свежей системе HF не открывался (#94).
    """
    import ssl

    import truststore

    return urllib.request.urlopen(url, timeout=timeout, context=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT))


LONG = "один раз, может занять несколько минут"  # чтобы долгая загрузка не казалась зависанием


def download(url, target, sha256=None):
    """Скачать url в target с ходом загрузки в stderr; sha256 - сверить, не совпала - OSError."""
    if offline():
        raise SystemExit(f"нет модели {url.rsplit('/', 1)[-1]}, а HF_HUB_OFFLINE=1 запрещает сеть: "
                         f"скачать - bormo setup без HF_HUB_OFFLINE")
    print(f"скачиваю {url} - {LONG}", file=sys.stderr, flush=True)
    tty = sys.stderr.isatty()
    with urlopen(url, DOWNLOAD_TIMEOUT_S) as src, open(target, "wb") as out:
        total = int(src.headers.get("Content-Length") or 0)
        shown = total >= 1 << 20  # мелкий файл - мгновенно, а "0 / 0 МБ" ничего не говорит
        done = tenth = 0
        while chunk := src.read(1 << 20):
            out.write(chunk)
            done += len(chunk)
            if shown and tty:  # в терминале - на месте
                print(f"\r  {done >> 20} / {total >> 20} МБ", end="", file=sys.stderr, flush=True)
            elif shown and done * 10 // total > tenth:  # агенту, в журнал фонового процесса - строкой на 10%
                tenth = done * 10 // total
                print(f"  {done >> 20} / {total >> 20} МБ", file=sys.stderr, flush=True)
        if shown and tty:
            print(file=sys.stderr)
    if total and done != total:  # связь оборвалась: http.client отдаёт короткий ответ без ошибки
        raise OSError(f"загрузка {url} оборвалась: получено {done} из {total} байт")
    if sha256 and _sha256(target) != sha256:
        raise OSError(f"{url}: контрольная сумма не совпала с закреплённой - файл подменён или перезалит, "
                      f"bormo его не возьмёт")


@contextlib.contextmanager
def _staging(parent, name):
    """Каталог в parent, где готовится модель перед переименованием на место; в конце удаляется.

    Не tempfile: в Windows его каталог закрыт для всех, кроме администраторов и владельца, и файлы сохраняют
    эти права после переименования - скачанное администратором не прочёл бы обычный пользователь (#253).
    """
    path = Path(parent) / f".{name}.{os.getpid()}.{threading.get_ident()}.tmp"
    shutil.rmtree(path, ignore_errors=True)
    path.mkdir(parents=True)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _archive(release, name):
    """Каталог модели из архива релиза sherpa-onnx, скачивает при отсутствии."""
    path = home() / name
    if path.is_dir():
        return path
    with _staging(home(), name) as tmp:
        archive = tmp / f"{name}.tar.bz2"
        download(f"{RELEASES}/{release}/{name}.tar.bz2", archive, SHA256.get(archive.name))
        with tarfile.open(archive) as tar:
            _extract(tar, tmp)
        try:
            (tmp / name).rename(path)
        except OSError:  # другой процесс скачал ту же модель раньше
            if not path.is_dir():
                raise
    return path


def _extract(tar, target):
    """Распаковать без путей наружу и ссылок. filter="data" есть с Python 3.11.4,
    пакет же ставится и на более ранние 3.11 - там те же проверки вручную."""
    if hasattr(tarfile, "data_filter"):
        tar.extractall(target, filter="data")
        return
    root = Path(target).resolve()
    for member in tar.getmembers():
        dest = (root / member.name).resolve()
        if not (member.isfile() or member.isdir()) or os.path.isabs(member.name) or \
                (dest != root and root not in dest.parents):
            raise OSError(f"архив модели с недопустимым элементом {member.name}")
    tar.extractall(target)


def _file(path, url):
    """Одиночный файл модели: свой временный файл у каждого процесса, подмена целиком."""
    if not path.is_file():
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.part")
        try:
            download(url, tmp, SHA256.get(path.name))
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
    """Все нужные файлы модели на месте (шаблоны вроде espeak-ng-data/** - главные файлы каталога)."""
    if path.is_file():
        return path.name == model.name
    for f in model.files:
        if f.endswith("/**"):
            folder = path / f[:-3]
            if not folder.is_dir() or not all((folder / x).exists() for x in REQUIRED_IN.get(f[:-3], ())):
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


def _hf_down_recently():
    """HF не отвечал меньше HF_RETRY_S назад: не спрашивать, брать уже скачанное."""
    try:
        return time.time() - _hf_down_marker().stat().st_mtime < HF_RETRY_S
    except OSError:
        return False


def _from_hf(model):
    """Модель из кэша HF; прежний каталог - перенести, недостающее - скачать.

    None - HF недоступен и модели в кэше нет.
    """
    path = _cached(model)
    if path:
        return path
    legacy = home() / model.name
    marker = _hf_down_marker()
    if _hf_down_recently() and complete(legacy, model):
        return None
    from huggingface_hub import constants, snapshot_download

    if constants.HF_HUB_OFFLINE:  # HF_HUB_OFFLINE=1 - только то, что уже скачано
        return None
    try:
        # недоступный HF библиотека переспрашивает с паузами полминуты - сначала быстрый запрос
        url = f"{constants.ENDPOINT}/api/models/{model.repo}/revision/{model.revision}"
        urlopen(urllib.request.Request(url, method="HEAD"), 10).close()
        if legacy.exists():
            moved = import_legacy(model, legacy)
            print(f"# {model.name}: в кэш Hugging Face перенесено файлов - {moved}", file=sys.stderr, flush=True)
        else:
            print(f"скачиваю {model.repo} с Hugging Face - {LONG}", file=sys.stderr, flush=True)
        path = Path(snapshot_download(model.repo, revision=model.revision, allow_patterns=model.files,
                                      cache_dir=hf_cache()))
    except Exception as e:  # нет сети, HF закрыт или недоступен - запасной источник  # noqa: BLE001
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
        if offline():  # недокачанное не удалять: скачать заново всё равно нельзя
            raise SystemExit(f"модель {model.name} скачана не полностью, а HF_HUB_OFFLINE=1 запрещает сеть: "
                             f"докачать - bormo setup без HF_HUB_OFFLINE")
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
    """Файлы голоса Piper для sherpa-onnx: VoiceFiles."""
    if name not in VOICES:
        raise SystemExit(f"нет голоса {name}, есть: {', '.join(VOICES)}")
    model = VOICES[name][0]
    if model.repo == PIPER_REPO:
        return piper_files(name, model)
    path = _model_dir(model)
    onnx = path / f"ru_RU-{name}-medium.onnx"
    return VoiceFiles(onnx, path / "tokens.txt", path / "espeak-ng-data", _inference(path / f"{onnx.name}.json"))


def espeak_data():
    # запасной каталог - home()/espeak-ng-data из архива, а не home()/<имя модели>, как у _from_hf:
    # без этой проверки HF спрашивался при каждой загрузке голоса, пауза на час не действовала (#142)
    archived = home() / "espeak-ng-data"
    cached = _cached(ESPEAK)  # словарь в кэше HF - он, даже когда HF недоступен
    if cached:
        return cached / "espeak-ng-data"
    if _hf_down_recently() and archived.is_dir() and all((archived / x).exists() for x in REQUIRED_IN["espeak-ng-data"]):
        return archived
    path = _from_hf(ESPEAK)
    if path:
        return path / "espeak-ng-data"
    return _archive(ESPEAK.release, "espeak-ng-data")  # в архиве - сам каталог espeak-ng-data


def _inference(config_path):
    """Настройки синтеза голоса (noise_scale, noise_w, length_scale) из его .onnx.json."""
    try:
        return json.loads(Path(config_path).read_text(encoding="utf-8")).get("inference") or {}
    except (OSError, ValueError, AttributeError):
        return {}


def piper_files(name, model):
    """Голос Piper 1.5: скачать, сверить сумму и один раз перевести в формат sherpa-onnx."""
    target = home() / "piper" / f"ru_RU-{name}-medium-{model.revision[:12]}"
    if not (target / "model.onnx").is_file():
        source = _from_hf(model)
        if source is not None:
            _convert_piper(source / Path(model.files[0]).parent, name, target)
        else:
            with tempfile.TemporaryDirectory(dir=home()) as tmp:
                _convert_piper(_piper_from_github(name, Path(tmp)), name, target)
    return VoiceFiles(target / "model.onnx", target / "tokens.txt", espeak_data(), _inference(target / "config.json"))


def _piper_from_github(name, folder):
    """Файлы голоса из релиза проекта на GitHub в folder, как в репозитории голосов Piper."""
    onnx = f"ru_RU-{name}-medium.onnx"
    files = [(onnx, onnx, PIPER_SHA256[name]), (f"{onnx}.json", f"{onnx}.json", SHA256[f"{onnx}.json"]),
             (f"ru_RU-{name}-medium.MODEL_CARD", "MODEL_CARD", SHA256[f"ru_RU-{name}-medium.MODEL_CARD"])]
    try:
        for remote, local, sha256 in files:
            download(f"{VOICES_RELEASE}/{remote}", folder / local, sha256)
    except OSError as e:
        raise SystemExit(f"голос {name}: Hugging Face недоступен, запасной источник на GitHub тоже "
                         f"({type(e).__name__}: {str(e)[:200]}); через зеркало HF - переменная HF_ENDPOINT") from e
    return folder


def _convert_piper(source, name, target):
    """Метаданные sherpa-onnx в модель и tokens.txt по phoneme_id_map; MODEL_CARD - рядом (лицензия)."""
    import hashlib

    onnx = source / f"ru_RU-{name}-medium.onnx"
    data = onnx.read_bytes()
    if hashlib.sha256(data).hexdigest() != PIPER_SHA256[name]:
        raise SystemExit(f"голос {name}: файл {onnx} не совпадает с закреплённой суммой, удалите его и повторите")
    config = json.loads((source / f"{onnx.name}.json").read_text(encoding="utf-8"))
    meta = {"model_type": "vits", "comment": "piper", "language": "Russian", "voice": config["espeak"]["voice"],
            "has_espeak": 1, "n_speakers": config["num_speakers"], "sample_rate": config["audio"]["sample_rate"]}
    # Piper 1.5 добавил дифтонги ("aɪ") одним символом, sherpa-onnx берёт только по одному знаку;
    # в русских записях они почти не встречаются (у dmitri - один раз)
    tokens = "".join(f"{symbol} {ids[0]}\n" for symbol, ids in config["phoneme_id_map"].items() if len(symbol) == 1)
    with _staging(target.parent, target.name) as tmp:
        (tmp / "model.onnx").write_bytes(data + onnx_metadata(meta))
        (tmp / "tokens.txt").write_text(tokens, encoding="utf-8")
        shutil.copyfile(source / f"{onnx.name}.json", tmp / "config.json")
        shutil.copyfile(source / "MODEL_CARD", tmp / "MODEL_CARD")
        try:
            tmp.rename(target)
        except OSError:  # другой процесс подготовил голос раньше
            if not (target / "model.onnx").is_file():
                raise


def _varint(value):
    out = bytearray()
    while True:
        byte, value = value & 0x7F, value >> 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def onnx_metadata(meta):
    """Поля metadata_props (номер 14 в ModelProto) в виде байтов protobuf.

    Дописанные в конец файла модели, они добавляются к её метаданным: повторяющееся поле
    protobuf можно продолжать в любом месте сообщения. Пакет onnx для этого не нужен.
    """
    out = bytearray()
    for key, value in meta.items():
        k, v = str(key).encode("utf-8"), str(value).encode("utf-8")
        entry = b"\x0a" + _varint(len(k)) + k + b"\x12" + _varint(len(v)) + v  # key = 1, value = 2
        out += b"\x72" + _varint(len(entry)) + entry  # поле 14, длина и байты
    return bytes(out)


def embedding():
    path = _from_hf(EMBEDDING)
    if path:
        return path / EMBEDDING.name
    return _file(home() / EMBEDDING.name, f"{RELEASES}/{EMBEDDING.release}/{EMBEDDING.name}")


def stress(download=True):
    """Каталог модели ударений RUAccent; None - её нет и скачать нельзя (или download=False).

    download=False - только уже скачанная: say --dry-run не качает модели.
    """
    return _from_hf(STRESS) if download else _cached(STRESS)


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
