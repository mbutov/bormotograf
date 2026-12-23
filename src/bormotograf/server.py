"""Фоновый процесс: `bormo serve`.

Каждый `bormo say` в отдельном процессе заново загружает библиотеки и
модель Piper: 0,9 с, а если файлы вытеснены из памяти - несколько секунд;
`transcribe` и `chat` так же загружают модель распознавания. Фоновый
процесс держит модели загруженными, команды передают ему запросы через
локальный сокет.

* Озвучка: `say` передаёт текст и ждёт, пока фраза доиграет.
* Распознавание: `transcribe` передаёт короткие файлы (до MAX_FILE_S),
  `chat` - фразы с микрофона; модель распознавания загружается при первом
  таком запросе. Очередь своя, озвучку не задерживает.
* Первая команда запускает процесс сама, следующие обращаются к нему.
* Процесс выходит после простоя (BORMO_SERVE_IDLE минут, по умолчанию 30)
  или по `bormo serve --stop`.
* Ответы играют строго по очереди запросов; следующий синтезируется, пока
  играет предыдущий.
* Если процесс не запустился, `say` озвучивает сам, как раньше.
  BORMO_NO_SERVER=1 - всегда сам.
* Вывод процесса - в журнал (server.log). Строки о загрузке моделей клиент,
  пока ждёт ответа, показывает у себя: при первом запуске процесс скачивает
  модели минутами, и команда без этого молчала бы (#125).

Адрес - 127.0.0.1 и порт из <кэш моделей>/server.json, там же ключ: файл
доступен только владельцу, запросы без ключа отклоняются.

Клиентская часть (request, stop, status) не загружает numpy и модели: на
этом и держится быстрый запуск `say`.
"""

import contextlib
import json
import os
import queue
import re
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import models

IDLE_MIN = 30
START_TIMEOUT_S = 120  # первый запуск с медленного диска бывает долгим
MAX_FILE_S = 300  # длинные файлы распознаёт сам transcribe: не занимать очередь надолго
REQUEST_S = 2  # столько даётся клиенту на отправку запроса
NOT_PLAYING = object()  # Server.playing_host, когда ничего не звучит
STOP_WAIT_S = 15  # serve --stop: столько ждать, пока процесс доиграет принятое, потом - остановить
RELAY_S = 0.5  # пока ждёт ответа, клиент так часто смотрит журнал процесса
# столько фоновый процесс может открывать одно устройство: hub.START_TIMEOUT_S, закрытие захвата
# (до 5 с) и вторая попытка вдвое дольше; клиент ждёт первую строку дольше, иначе ошибка
# "устройство не открылось" до него не доходит (#133)
OPEN_WAIT_S = 60
OUTBOX_MAX = 1000  # событий в очереди подписчика: больше - клиент давно не читает, соединение закрыть
MAX_REQUEST = 64 << 20  # запрос длиннее не читается: самый большой - фраза на распознавание, меньше 1 МБ
# В потоках очередей ловится и SystemExit: им модули bormo сообщают об ошибке пользователя
# ("нет голоса", "нет устройства"). Непойманный, он молча завершил бы поток очереди, и все
# следующие запросы ждали бы ответа вечно.
FAILURES = (Exception, SystemExit)


def _info_path():
    return models.home() / "server.json"


def _log_path():
    return models.home() / "server.log"


def _version():
    """Версия bormo и отпечаток окружения: после обновления или установки
    torch для Silero старый процесс уступает место новому."""
    import hashlib

    from . import installed_version

    packages = Path(__file__).resolve().parent.parent  # site-packages окружения bormo
    try:
        names = sorted(p.name for p in packages.iterdir() if p.name.endswith(".dist-info"))
    except OSError:
        names = []
    return f"{installed_version()} {hashlib.sha1(' '.join(names).encode()).hexdigest()[:12]}"


# --- клиент ----------------------------------------------------------------


def _read_info():
    try:
        return json.loads(_info_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class Relay:
    """Строки журнала фонового процесса о загрузке моделей - в stderr клиента.

    Только они: ответ на say и так приходит после воспроизведения, и общее
    "процесс ещё работает" появлялось бы на каждой длинной фразе. Журнал
    читается с места, где он кончался при создании Relay.
    """

    DOWNLOAD = re.compile(r"скачиваю |\s+\d+ / \d+ МБ$|# Hugging Face недоступен|# .*в кэш Hugging Face")

    def __init__(self, path=None, stream=None):
        self.path = Path(path or _log_path())
        self.stream = stream or sys.stderr
        try:
            self.pos = self.path.stat().st_size
        except OSError:
            self.pos = 0

    def poll(self):
        try:
            with open(self.path, "rb") as log:
                size = log.seek(0, os.SEEK_END)
                self.pos = min(self.pos, size)  # журнал обрезал запуск процесса: старое не показывать
                log.seek(self.pos)
                data = log.read()
        except OSError:
            return
        end = data.rfind(b"\n")
        if end < 0:  # строка ещё пишется
            return
        self.pos += end + 1
        for line in data[:end].decode("utf-8", "replace").split("\n"):
            line = line.split("\r")[-1].rstrip()  # из строки с ходом на месте - последнее состояние
            if self.DOWNLOAD.match(line):
                print(line, file=self.stream, flush=True)


def _call(info, message, timeout=None, relay=None):
    """Отправить запрос и дождаться ответа. Ошибка соединения - OSError.

    relay - пока ответа нет, показывать загрузку моделей из журнала процесса.
    """
    with socket.create_connection(("127.0.0.1", info["port"]), timeout=5) as conn:
        conn.settimeout(timeout if relay is None else RELAY_S)
        conn.sendall((json.dumps({**message, "key": info["key"]}, ensure_ascii=False) + "\n").encode("utf-8"))
        deadline = None if timeout is None else time.monotonic() + timeout
        data = b""
        while not data.endswith(b"\n"):
            try:
                chunk = conn.recv(65536)
            except TimeoutError:
                if relay is None or (deadline is not None and time.monotonic() > deadline):
                    raise
                relay.poll()
                continue
            if not chunk:
                raise ConnectionError("фоновый процесс закрыл соединение")
            data += chunk
    return json.loads(data)


def _alive(info):
    try:
        return info is not None and _call(info, {"cmd": "ping"}, timeout=5).get("ok")
    except (OSError, ValueError):
        return False


LOG_MAX = 1 << 20  # журнал больше 1 МБ при запуске обрезается до последних LOG_KEEP
LOG_KEEP = 256 << 10


def trim(path, limit=LOG_MAX, keep=LOG_KEEP):
    """Оставить конец файла, если он вырос больше limit: журналы только дописываются."""
    try:
        if path.stat().st_size <= limit:
            return
        with open(path, "rb") as f:
            f.seek(-keep, os.SEEK_END)
            tail = f.read()
        tail = tail[tail.find(b"\n") + 1:]  # с начала строки
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_bytes(tail)
        os.replace(tmp, path)
    except OSError:  # нет файла или занят (Windows) - в другой раз
        pass


def asr_key(asr):
    """Модель подписки: None - модель по умолчанию, в том числе названная явно (`--asr ru-en`).
    Иначе фраза распознавалась бы дважды, под ключами None и "ru-en"."""
    return None if asr in (None, "", models.DEFAULT_ASR) else asr


def _spawn(idle_min=None):
    trim(_log_path())
    cmd = [sys.executable, "-m", "bormotograf.supervisor"]  # сторож запустит рабочий процесс
    if idle_min:
        cmd += ["--idle", f"{idle_min:g}"]
    if sys.platform == "darwin":  # микрофон и звук выхода - с разрешения Бормотограф.app, а не терминала (#110)
        from . import native

        cmd = native.hosted(cmd)
    env = {**os.environ, "BORMO_NO_UPDATE_CHECK": "1"}
    # устройства и модель распознавания каждая команда называет сама: иначе `chat --asr ru`,
    # запустивший фоновый процесс, сменил бы модель по умолчанию всем следующим клиентам
    for name in ("BORMO_MIC", "BORMO_SPEAKER", "BORMO_ASR"):
        env.pop(name, None)
    # у процесса своя копия дескриптора: здесь лог закрывается сразу (в Windows открытый файл не удалить)
    with open(_log_path(), "a", encoding="utf-8") as log:
        if sys.platform == "win32":
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env, creationflags=flags)
        else:
            subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env,
                             start_new_session=True)


def _supervisor_call(cmd):
    """Ответ сторожа на команду или None - сторожа нет."""
    try:
        info = json.loads((models.home() / "supervisor.json").read_text(encoding="utf-8"))
        return _call(info, {"cmd": cmd}, timeout=3)
    except (OSError, ValueError, KeyError):
        return None


def _supervisor_alive():
    """Сторож жив: тогда рабочий процесс он запустит или перезапустит сам."""
    return bool((_supervisor_call("ping") or {}).get("ok"))


_gave_up = False  # фоновый процесс не поднялся: в этой команде больше не ждать
_why = None  # почему эта команда работает без фонового процесса, если не "не запустился"


def _no_server_note():
    return _why or f"# фоновый процесс не запустился, см. {_log_path()}"


def _subscribers(info):
    """Сколько клиентов слушают фразы у процесса; старый (до счёта подписок) - сколько запросов в работе."""
    try:
        answer = _call(info, {"cmd": "ping"}, timeout=5)
    except (OSError, ValueError):
        return 0
    return answer["listening"] if "listening" in answer else answer.get("queued", 0)


def _connect(idle_min=None):
    """Данные живого процесса текущей версии; при необходимости запустить его."""
    global _gave_up, _why
    if _gave_up:
        return None
    info = _read_info()
    if _alive(info):
        if info.get("version") == _version():
            return info
        busy = _subscribers(info)
        if busy:  # live на звонке или chat у другой версии bormo не обрывать: эта команда - без него
            _gave_up = True
            _why = (f"# фоновый процесс другой версии bormo ({info.get('version', '?').split()[0]}) "
                    f"слушает для {busy} клиентов, работаю без него")
            return None
        try:  # после обновления bormo старый процесс уступает место новому (и сторож с ним)
            _call(info, {"cmd": "stop"}, timeout=30)
        except (OSError, ValueError):
            pass
    lock = models.home() / "server.lock"
    owner, spawned, seen = False, False, False
    deadline = time.time() + START_TIMEOUT_S
    relay = Relay()
    try:
        while time.time() < deadline:
            info = _read_info()
            if info and info.get("version") == _version() and _alive(info):
                return info
            relay.poll()
            if not spawned and not _supervisor_alive():  # сторожа нет - запустить, иначе ждать его рабочего
                if not owner:
                    try:
                        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                        os.close(fd)
                        owner = True
                    except FileExistsError:  # запускает другой say; зависшую отметку не ждём дольше таймаута
                        try:
                            owner = time.time() - lock.stat().st_mtime > START_TIMEOUT_S
                        except OSError:  # тот say как раз закончил и убрал отметку
                            time.sleep(0.2)
                            continue
                        if owner:
                            lock.touch()
                if owner:
                    _spawn(idle_min)
                    spawned = True
                    relay = Relay()  # _spawn обрезает журнал
            elif spawned:
                alive = _supervisor_alive()
                seen = seen or alive
                if seen and not alive:  # сторож сдался (рабочий процесс падает снова и снова): ждать нечего
                    break
            time.sleep(0.2)
        _gave_up = True
        return None
    finally:
        if owner:
            lock.unlink(missing_ok=True)


def _request(message):
    """Ответ фонового процесса или None, если его нет и делать самому."""
    if os.environ.get("BORMO_NO_SERVER"):
        return None
    info = _connect()
    if info is None:
        print(_no_server_note(), file=sys.stderr)
        return None
    try:
        answer = _call(info, message, relay=Relay())
    except (OSError, ValueError):
        return None
    if answer.get("local"):
        return None
    if not answer.get("ok"):
        raise SystemExit(answer.get("error") or "ошибка фонового процесса")
    return answer


class OutputFile:
    """Файл, который пишет фоновый процесс (`say -o`). В macOS он работает от имени Бормотограф.app,
    и запись в "Документы" или на "Рабочий стол" потребовала бы у приложения ещё одно разрешение (#111):
    там он пишет во временный каталог, а на место файл переносит эта команда. cancel() - не переносить
    (делали сами, без фонового процесса)."""

    def __init__(self, target):
        self.target = self.path = target
        self.folder = None
        self.cancelled = False
        if target and sys.platform == "darwin":
            import tempfile

            self.folder = tempfile.mkdtemp(prefix="bormo-")
            self.path = os.path.join(self.folder, "out" + os.path.splitext(target)[1])

    def cancel(self):
        self.cancelled = True
        self.path = self.target

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *_):
        import shutil

        keep = False
        try:
            if self.folder and exc_type is None and not self.cancelled and os.path.exists(self.path):
                try:
                    shutil.move(self.path, self.target)
                except OSError as e:  # каталог пропал, нет прав, диск полон: готовый файл не выбрасывать
                    keep = True
                    raise SystemExit(f"-o: не удалось записать {self.target}: {e.strerror or e}; "
                                     f"готовый файл - {self.path}") from None
        finally:
            if self.folder and not keep:
                shutil.rmtree(self.folder, ignore_errors=True)
        return False


def check_target(path):
    """say -o: каталог файла есть и доступен на запись - проверить до синтеза. Иначе в Linux ошибку
    дал бы фоновый процесс, а в macOS - перенос готового файла (OutputFile)."""
    folder = os.path.dirname(os.path.abspath(path))  # "ответ.ogg" - текущий каталог
    if not os.path.isdir(folder):
        raise SystemExit(f"-o: нет каталога {folder}")
    if not os.access(folder, os.W_OK):
        raise SystemExit(f"-o: нет прав на запись в {folder}")


def request(**message):
    """Выполнить запрос в фоновом процессе. False - процесса нет, делать самому."""
    return _request(message) is not None


def answer(**message):
    """Весь ответ фонового процесса или None - делать самому."""
    return _request(message)


def ask(**message):
    """Результат запроса в фоновом процессе или None - делать самому."""
    answer = _request(message)
    return None if answer is None else answer.get("value")


def listen(**message):
    """Подписка на фразы в фоновом процессе: (имена устройств, итератор событий) или None - слушать самому.

    События: {"t": начало, "who": "mic"|"out", "text": ...}, {"note": ...}, {"error": ...},
    с speech=True - ещё {"speech": true|false} (речь началась, кончилась).
    """
    if os.environ.get("BORMO_NO_SERVER"):
        return None
    info = _connect()
    if info is None:
        print(_no_server_note(), file=sys.stderr)
        return None
    try:
        # устройства открываются по очереди: на каждое - OPEN_WAIT_S
        wait = 10 + OPEN_WAIT_S * max(len(message.get("sources") or ()), 1)
        conn = socket.create_connection(("127.0.0.1", info["port"]), timeout=wait)
        conn.sendall((json.dumps({**message, "cmd": "listen", "key": info["key"]}) + "\n").encode("utf-8"))
        stream = conn.makefile(encoding="utf-8")
        first = json.loads(stream.readline() or "{}")
    except (OSError, ValueError):
        return None
    if not first.get("ok"):
        conn.close()
        if first.get("error") in (None, "unknown command"):
            return None  # старый процесс без listen
        raise SystemExit(first["error"])
    conn.settimeout(None)

    def events():
        try:
            for line in stream:
                yield json.loads(line)
        # Windows: процесс пропал - соединение сброшено, а не закрыто; ValueError - строка
        # оборвана посреди отправки: тоже обрыв связи, а не трассировка у клиента (#137)
        except (OSError, ValueError):
            pass
        finally:
            conn.close()

    if message.get("raw"):  # запись: соединение держит источники, события не нужны
        return first.get("names") or {}, first.get("paths") or {}, conn
    return first.get("names") or {}, events()


RECONNECT_S = 90  # столько ждать нового рабочего процесса после обрыва


def follow(**message):
    """Фразы из фонового процесса, переживая его перезапуск: (имена устройств, итератор) или None.

    Оборвалась связь (рабочий процесс упал, сторож его перезапускает) -
    переподключиться и попросить фразы после последней полученной.
    """
    began = time.time()
    first = listen(**message)
    if first is None:
        return None
    names, events = first

    def run(events):
        # по источникам: фраза микрофона может прийти позже фразы собеседника,
        # начавшейся чуть позже неё, - это не повтор
        last = {}
        while True:
            for event in events:
                if "error" in event:
                    yield event
                    return
                if "note" in event:  # предупреждение (микрофон молчит нулями): фразы идут дальше
                    print(f"# {event['note']}", file=sys.stderr, flush=True)
                    continue
                if "speech" in event:  # начало и конец речи: не фраза, отметок времени нет
                    yield event
                    continue
                who = event.get("who")
                if who in last and event["t"] <= last[who]:
                    continue  # новый рабочий распознал заново то, что уже пришло
                last[who] = event["t"]
                yield event
            print("# связь с фоновым процессом прервалась, переподключаюсь", file=sys.stderr, flush=True)
            deadline = time.time() + RECONNECT_S
            again = None
            while again is None and time.time() < deadline:
                time.sleep(1)
                try:
                    # с самой ранней из последних фраз источников; у источника без фраз - с подключения
                    since = min([last.get(who, began - 1) for who in names] or [began - 1])
                    again = listen(**message, since=since)
                except SystemExit as e:
                    yield {"error": str(e)}
                    return
            if again is None:
                yield {"error": "фоновый процесс не вернулся"}
                return
            print("# снова на связи", file=sys.stderr, flush=True)
            events = again[1]

    return names, run(events)


class RemoteRecognizer:
    """Распознавание фраз `chat` в фоновом процессе; без него - своя модель."""

    def __init__(self, asr=None):
        self.asr = asr
        self.local = None
        self.info = None if os.environ.get("BORMO_NO_SERVER") else _connect()
        if self.info:
            try:  # загрузить модель заранее, пока пользователь молчит
                _call(self.info, {"cmd": "warm", "asr": asr}, timeout=10)
            except (OSError, ValueError):
                self.info = None

    def __call__(self, audio):
        if self.info:
            import base64

            pcm = base64.b64encode(audio.astype("<f4").tobytes()).decode()
            try:
                answer = _call(self.info, {"cmd": "recognize", "pcm": pcm, "asr": self.asr}, timeout=300,
                               relay=Relay())  # первая фраза: процесс может скачивать модель
                if answer.get("ok"):
                    return answer["value"]
            except (OSError, ValueError):
                pass
            self.info = None  # процесс пропал - дальше сами
        if self.local is None:
            from . import stt

            self.local = stt.Recognizer(model=self.asr)
        return self.local(audio)


def stop(quiet=False):
    """Остановить фоновый процесс и дождаться, пока он перестанет отвечать."""
    info = _read_info()
    if not _alive(info):
        # рабочий не отвечает (загружается, завис, доигрывает), а сторож жив и поднял бы его снова
        if (_supervisor_call("stop") or {}).get("ok"):
            for _ in range(150):
                if not _supervisor_alive():
                    break
                time.sleep(0.1)
            time.sleep(0.5)
            print("фоновый процесс остановлен", file=sys.stderr)
        elif not quiet:
            print("фоновый процесс не запущен", file=sys.stderr)
        return 0
    pid = info["pid"]
    _call(info, {"cmd": "stop"}, timeout=60)
    # приём запросов он закрывает сразу, а доигрывает и дораспознаёт принятое: ждать выхода самого
    # процесса, а не "не отвечает" - иначе update в Windows шёл бы по занятым файлам (#135)
    if not _wait(lambda: not models.pid_alive(pid), STOP_WAIT_S):
        print(f"фоновый процесс {pid} ещё доигрывает принятое, останавливаю", file=sys.stderr)
        if not (_supervisor_call("stop") or {}).get("ok"):  # без сторожа - сам
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGTERM)
        _wait(lambda: not models.pid_alive(pid), STOP_WAIT_S)
    _wait(lambda: not _supervisor_alive(), STOP_WAIT_S)  # и сторож: он закрывает захваты и выходит следом
    time.sleep(0.5)  # Windows: файлы процесса освобождаются после выхода
    if models.pid_alive(pid) or _supervisor_alive():
        print(f"фоновый процесс {pid} не вышел", file=sys.stderr)
        return 1
    print(f"фоновый процесс {pid} остановлен", file=sys.stderr)
    return 0


def _wait(done, seconds):
    """Ждать done() до seconds секунд; True - дождались."""
    deadline = time.monotonic() + seconds
    while not done():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)
    return True


def status():
    info = _read_info()
    if not _alive(info):
        print("фоновый процесс не запущен")
        return 1
    answer = _call(info, {"cmd": "ping"}, timeout=5)
    print(f"фоновый процесс {info['pid']}, bormotograf {info['version'].split()[0]}, порт {info['port']}, "
          f"запросов в работе {answer.get('queued', 0)}, слушают {answer.get('listening', 0)}, "
          f"выход после {answer.get('idle_min')} мин простоя")
    return 0


# --- сервер ----------------------------------------------------------------


class Server:
    """Очередь озвучки: поток синтеза и поток воспроизведения, порядок - как пришли.

    synthesize(text, engine, voice, speed) -> (samples, rate),
    play(samples, rate, speaker, host), write(path, samples, rate) - подменяются в тестах.
    """

    def __init__(self, synthesize, play, write, idle_min=IDLE_MIN, recognize=None, warm=None, hub=None):
        """recognize(message) -> значение ответа на "recognize" и "transcribe", LocalOnly - пусть клиент сам;
        warm(kind, message) - загрузить модели заранее ("tts" при запуске, "asr" по запросу warm);
        hub - подписки на звук (hub.Hub) для "listen".

        play(samples, rate, speaker, host, text, stop) -> True, если замолчал по stop: пользователь
        перебил агента (interrupt). Тогда не играются и ответы, пришедшие до перебивания."""
        self.synthesize, self.play, self.write = synthesize, play, write
        self.hub = hub
        self.recognize, self.warm = recognize, warm
        self.asr_jobs = queue.Queue()
        self.idle_s = idle_min * 60
        self.key = secrets.token_hex(16)
        self.jobs = queue.Queue()
        self.ready = queue.Queue(maxsize=2)  # синтезированные, ждут воспроизведения
        self.stop_playing = threading.Event()  # пользователь перебил агента
        # по машинам воспроизведения (None - эта): перебивание на одной машине не обрывает и не
        # выбрасывает ответы для другой (#136)
        self.cut = {}  # машина -> время перебивания: ответы, пришедшие раньше, не играть
        self.playing_host = NOT_PLAYING
        self.busy = 0  # запросы в работе и подписки: пока не 0, процесс не выходит по простою
        self.listeners = 0  # из них подписки chat, live, listen
        self.last = time.time()
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.sock.settimeout(1.0)
        self.port = self.sock.getsockname()[1]

    def _touch(self, delta=0, listening=False):
        with self.lock:
            self.busy += delta
            if listening:
                self.listeners += delta
            self.last = time.time()

    def _synth_loop(self):
        if self.warm:
            try:
                self.warm("tts", {})
            except FAILURES as e:  # без прогрева модель загрузится по первому запросу, ошибка - клиенту;
                # SystemExit (голос не скачался) молча завершил бы поток, и say ждал бы вечно (#93)
                print(f"# прогрев синтеза: {e}", file=sys.stderr, flush=True)
        while True:
            job = self.jobs.get()
            if job is None:
                self.ready.put(None)
                return
            conn, msg = job
            try:
                samples, rate = self.synthesize(msg["text"], msg.get("engine") or "piper", msg.get("voice"),
                                                msg.get("speed") or 1.0)
                if msg.get("out"):
                    self.write(msg["out"], samples, rate)
                    self._answer(conn, {"ok": True})
                    continue
                self.ready.put((conn, msg, samples, rate))
            except FAILURES as e:  # ошибка уходит клиенту
                self._answer(conn, {"ok": False, "error": str(e) or type(e).__name__})

    def _play_loop(self):
        while True:
            item = self.ready.get()
            if item is None:
                return
            conn, msg, samples, rate = item
            if _closed(conn):  # say прервали до начала воспроизведения - не играть
                self._answer(conn, None)
                continue
            if msg.get("_t", 0) < self.cut.get(msg.get("ssh"), 0.0):  # перебили агента: остаток ответа не нужен
                self._answer(conn, {"ok": True, "interrupted": True})
                continue
            try:
                self.stop_playing.clear()
                self.playing_host = msg.get("ssh")
                args = (samples, rate, msg.get("speaker"), msg.get("ssh"), msg.get("text"), self.stop_playing)
                answer = {"ok": True}
                if msg.get("mute_mic"):  # подсказка на звонке без наушников: собеседники её не услышат
                    from . import mute

                    with mute.Muted(msg.get("mic"), msg.get("ssh"), notify=_tell_supervisor) as muted:
                        interrupted = self.play(*args)
                    if muted.problem:  # микрофон не выключился: агент должен узнать, а не думать, что обошлось
                        answer["note"] = muted.problem
                else:
                    interrupted = self.play(*args)
                if interrupted:
                    self.cut[msg.get("ssh")] = time.time()
                    if self.hub:  # образец голоса агента - до момента, когда звук смолк
                        self.hub.stopped(msg.get("ssh"), self.cut[msg.get("ssh")])
                    answer["interrupted"] = True
                self.playing_host = NOT_PLAYING
                self._answer(conn, answer)
            except FAILURES as e:
                self.playing_host = NOT_PLAYING
                if self.hub:  # звук оборвался или не начинался: образец голоса агента - только до этого момента,
                    # иначе несыгранный ответ вычитался бы из микрофона и отсеивал фразы пользователя (#91)
                    self.hub.stopped(msg.get("ssh"))
                self._answer(conn, {"ok": False, "error": str(e) or type(e).__name__})

    def interrupt(self, host):
        """Пользователь перебил агента на машине host: оборвать ответ, если звучит там (#136)."""
        if self.playing_host is not NOT_PLAYING and self.playing_host == host:
            self.stop_playing.set()

    def _asr_loop(self):
        while True:
            job = self.asr_jobs.get()
            if job is None:
                return
            conn, msg = job  # у warm соединения нет: клиенту уже ответили
            try:
                if msg["cmd"] == "warm":
                    if self.warm:
                        self.warm("asr", msg)
                    self._answer(None, None)
                    continue
                self._answer(conn, {"ok": True, "value": self.recognize(msg)})
            except LocalOnly:
                self._answer(conn, {"ok": False, "local": True})
            except FAILURES as e:
                if conn is None:  # модель не загрузилась заранее - загрузится по первому запросу
                    print(f"# прогрев распознавания: {str(e) or type(e).__name__}", file=sys.stderr, flush=True)
                self._answer(conn, {"ok": False, "error": str(e) or type(e).__name__})

    def _answer(self, conn, answer):
        """Ответить и закрыть соединение; conn None - отвечать некому, запрос просто закончен."""
        try:
            if conn is not None and answer is not None:
                conn.sendall((json.dumps(answer, ensure_ascii=False) + "\n").encode("utf-8"))
        except OSError:
            pass
        finally:
            if conn is not None:
                conn.close()
            self._touch(-1)

    def _handle(self, conn):
        try:
            # срок - на весь запрос, а не на каждый кусок: запросы читаются по одному, и молчащее
            # или цедящее по байту соединение не должно держать остальных (и ping сторожа)
            deadline = time.monotonic() + REQUEST_S
            data = b""
            while not data.endswith(b"\n"):
                conn.settimeout(max(deadline - time.monotonic(), 0.001))
                chunk = conn.recv(65536)
                if not chunk or len(data) > MAX_REQUEST:
                    conn.close()
                    return
                data += chunk
            msg = json.loads(data)
            if not isinstance(msg, dict):
                raise TypeError("запрос - не объект")
            conn.settimeout(None)
        except (OSError, ValueError, TypeError):
            conn.close()
            return
        if msg.get("key") != self.key:
            conn.sendall(b'{"ok": false, "error": "wrong key"}\n')
            conn.close()
            return
        cmd = msg.get("cmd")
        if cmd == "ping":
            with self.lock:
                counts = {"queued": self.busy - self.listeners, "listening": self.listeners}
            conn.sendall((json.dumps({"ok": True, **counts, "idle_min": self.idle_s // 60}) + "\n").encode())
            conn.close()
        elif cmd == "stop":
            self.stopping.set()
            conn.sendall(b'{"ok": true}\n')
            conn.close()
        elif cmd == "say":
            self._touch(+1)
            msg["_t"] = time.time()
            self.jobs.put((conn, msg))
        elif cmd == "listen" and self.hub:
            self._touch(+1, listening=True)  # пока слушают, процесс не выходит по простою
            threading.Thread(target=self._listen, args=(conn, msg), daemon=True).start()
        elif cmd in ("recognize", "transcribe", "warm") and self.recognize:
            if cmd == "warm":
                conn.sendall(b'{"ok": true}\n')
                conn.close()
                conn = None
            self._touch(+1)
            self.asr_jobs.put((conn, msg))
        else:
            conn.sendall(b'{"ok": false, "error": "unknown command"}\n')
            conn.close()

    def _listen(self, conn, msg):
        """listen: подписка на источники звука, фразы - строками JSON, пока клиент не закрыл соединение.

        Первой строкой клиент ждёт ответ на подписку. Пропущенные фразы и предупреждение об
        источнике подписка шлёт ещё до своего конца, а новые фразы идут из потока распознавания:
        всё это копится и уходит после ответа, фразы - по времени. Иначе клиент принимал первую
        фразу за отказ и не мог переподключиться именно тогда, когда было что досылать.
        """
        lock = threading.Lock()
        held = []  # события до ответа на подписку; None - ответ ушёл, дальше - в очередь соединения
        # своя очередь и поток записи: клиент, который не читает (Ctrl+Z), не держит фразы остальным
        outbox = queue.Queue(maxsize=OUTBOX_MAX)

        def write(event):
            conn.sendall((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))

        def drop():
            """Клиент давно не читает: закрыть, очнувшись, он переподключится и получит пропущенное."""
            try:
                conn.shutdown(socket.SHUT_RDWR)  # в Linux и macOS будит recv ниже
                if sys.platform == "win32":  # в Windows recv будит только закрытие
                    conn.close()
            except OSError:
                pass

        def send(event):
            with lock:
                if held is not None:
                    held.append(event)
                    return
            try:
                outbox.put_nowait(event)
            except queue.Full:
                drop()

        def writer():
            while True:
                event = outbox.get()
                if event is None:
                    return
                try:
                    write(event)
                except OSError:
                    drop()  # клиент ушёл - подписку снимет цикл ниже
                    return

        def answer(first):
            nonlocal held
            # под блокировкой - только забрать накопленное: писать под ней - поток рассылки ждал бы в send()
            # клиента, который не читает. Новые фразы тем временем копятся в outbox, а поток записи
            # запускается после answer(), то есть они уйдут после накопленного; outbox переполнится - drop()
            with lock:
                events, held = held, None
            try:
                write(first)
                phrases = sorted((e for e in events if "t" in e), key=lambda e: e["t"])
                for event in [e for e in events if "t" not in e] + phrases:
                    write(event)
            except OSError:
                pass

        sid = None
        try:
            specs = [(kind, msg.get("mic") if kind == "mic" else msg.get("speaker"),
                      msg.get("ssh")) for kind in msg.get("sources") or ["mic"]]
            try:
                if msg.get("asr") and msg["asr"] not in models.ASR:  # иначе на этом падала бы каждая фраза
                    raise SystemExit(f"нет модели распознавания {msg['asr']}, есть: {', '.join(models.ASR)}")
                sid, names, paths = self.hub.subscribe(specs, send, asr_key(msg.get("asr")), msg.get("since"),
                                                       bool(msg.get("raw")), msg.get("mic_flags") or (),
                                                       bool(msg.get("interrupt")), msg.get("voice"),
                                                       bool(msg.get("speech")))
            except SystemExit as e:
                answer({"ok": False, "error": str(e)})
                return
            answer({"ok": True, "names": names, "paths": paths})
            threading.Thread(target=writer, daemon=True).start()
            while True:  # клиент ничего не шлёт, ждём закрытия
                if not conn.recv(1024):
                    break
        except OSError:
            pass
        finally:
            if sid is not None:
                self.hub.unsubscribe(sid)
            try:
                outbox.put_nowait(None)  # поток записи - закончить
            except queue.Full:
                pass  # он уже вышел или выйдет на закрытом соединении
            conn.close()
            self._touch(-1, listening=True)

    def run(self, on_ready=None, on_leaving=None):
        """on_leaving() - запросы больше не принимаются, процесс доигрывает принятое и выходит."""
        workers = [threading.Thread(target=self._synth_loop, daemon=True),
                   threading.Thread(target=self._play_loop, daemon=True),
                   threading.Thread(target=self._asr_loop, daemon=True)]
        for w in workers:
            w.start()
        if on_ready:
            on_ready(self)
        while not self.stopping.is_set():
            with self.lock:
                idle = self.busy == 0 and time.time() - self.last > self.idle_s
            if idle:
                break
            try:
                conn, _ = self.sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            # простой считается от последнего запроса с работой (_touch в say, listen,
            # распознавании): ping сторожа раз в 2 с не должен держать процесс вечно
            try:
                self._handle(conn)
            except FAILURES as e:  # один запрос не останавливает приём остальных
                print(f"# запрос отклонён: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
                conn.close()
        self.sock.close()
        if on_leaving:
            on_leaving()
        if self.hub:  # подписчики (chat, live) должны выйти, а не поднимать процесс заново
            self.hub.close("фоновый процесс остановлен (bormo serve --stop)" if self.stopping.is_set() else
                           "фоновый процесс вышел")
        self.asr_jobs.put(None)
        self.jobs.put(None)  # доиграть принятое и выйти
        for w in workers:
            w.join(timeout=600)


def _tell_supervisor(key, command):
    """Сторожу: микрофон выключен (command вернёт его) или уже включён (None)."""
    from . import supervisor

    if supervisor.address():
        try:
            supervisor.call({"cmd": "muted", "mic": key, "command": command})
        except OSError:
            pass


class LocalOnly(Exception):
    """Запрос лучше выполнить в самой команде (длинный файл)."""


def _closed(conn):
    """Клиент закрыл соединение (say прервали)."""
    import select

    try:
        readable, _, _ = select.select([conn], [], [], 0)
        return bool(readable) and conn.recv(1, socket.MSG_PEEK) == b""
    except OSError:
        return True


def start(idle_min=None):
    """bormo serve: запустить фоновый процесс отдельно от терминала и вернуть консоль."""
    current = _read_info()
    if _alive(current) and current.get("version") == _version():
        print(f"фоновый процесс уже запущен: {current['pid']}, порт {current['port']}", file=sys.stderr)
        return 0
    info = _connect(idle_min)
    if not info:
        print(_why.lstrip("# ") + "; заменить его - bormo serve --stop, потом bormo serve" if _why
              else f"фоновый процесс не запустился, журнал: {_log_path()}", file=sys.stderr)
        return 1
    idle = idle_min or float(os.environ.get("BORMO_SERVE_IDLE") or IDLE_MIN)
    print(f"фоновый процесс {info['pid']} запущен, порт {info['port']}, выход после {idle:g} мин простоя; "
          f"остановить - bormo serve --stop", file=sys.stderr)
    return 0


def serve(idle_min=None):
    """bormo serve --foreground: фоновый процесс в этом терминале, до Ctrl+C."""
    from . import playback, testing, tts

    idle_min = idle_min or float(os.environ.get("BORMO_SERVE_IDLE") or IDLE_MIN)
    current = _read_info()
    if _alive(current):
        print(f"фоновый процесс уже запущен: {current['pid']}", file=sys.stderr)
        return 0
    engines = {}

    def synth_for(engine, voice=None):
        key = tts.voice_key(engine, voice)  # без скорости: она - в вызове
        if key not in engines:
            engines[key] = testing.Synth() if os.environ.get(testing.MODELS) else tts.engine(*key)
        return engines[key]

    def synthesize(text, engine, voice, speed):
        synth = synth_for(engine, voice)
        return synth(text, speed), synth.rate

    recognizers = {}
    asr_lock = threading.Lock()  # одна модель на запросы и на фразы подписок

    def recognizer(name):
        from . import stt

        name = name or os.environ.get("BORMO_ASR") or models.DEFAULT_ASR
        if name not in recognizers:
            recognizers[name] = (testing.Recognizer(name) if os.environ.get(testing.MODELS)
                                 else stt.Recognizer(model=name))
        return recognizers[name]

    def recognize_phrase(samples, asr):
        with asr_lock:
            return recognizer(asr)(samples)

    def recognize(msg):
        from . import transcribe

        if msg["cmd"] == "recognize":
            import base64

            import numpy as np

            return recognize_phrase(np.frombuffer(base64.b64decode(msg["pcm"]), dtype="<f4"), msg.get("asr"))
        seconds = transcribe.duration(msg["path"])
        if not seconds or seconds > MAX_FILE_S:  # без длительности в заголовке (webm, незакрытый mkv) - как длинный
            raise LocalOnly
        with asr_lock:
            return transcribe.labeled_phrases(msg["path"], recognizer(msg.get("asr")), me=msg.get("me") or "я",
                                              them=msg.get("them") or "собеседник",
                                              said=[tuple(x) for x in msg.get("said") or ()])

    def warm(kind, msg):
        if kind == "tts":
            synth_for("piper")
        else:
            recognizer(msg.get("asr"))

    from . import supervisor
    from .hub import Hub

    adopt = ()
    if supervisor.address():
        supervisor.watch_stdin()  # сторожа нет - выйти
        try:
            captures = supervisor.call({"cmd": "captures"})
        except OSError:
            captures = []
        adopt = [c for c in captures if c.get("alive")]
        for dead in (c for c in captures if not c.get("alive")):  # умер без рабочего: журнал - удалить (#137)
            try:
                supervisor.call({"cmd": "release", "path": dead["path"]})
            except (OSError, KeyError):
                pass
        if adopt:
            print(f"# подхватываю захваты звука: {len(adopt)}", file=sys.stderr, flush=True)
    extractor = []

    def embed(samples):
        """Нормированный отпечаток голоса фразы (chat --voice)."""
        from . import speakers

        if not extractor:
            extractor.append(speakers.extractor())
        return speakers.embed(extractor[0], samples)

    hub = Hub(recognize_phrase, playback.is_echo, adopt=adopt, embed=embed)

    def play(samples, rate, speaker=None, host=None, text="", stop=None):
        # образец голоса агента (вычесть из микрофона) - с момента, когда звук начался: по ssh это
        # после подключения и буфера pacat
        def started(t):
            hub.played(samples, rate, host, start=t, text=text)

        # кусками, с проверкой stop, - только если кто-то слушает с interrupt; иначе как всегда, целиком
        stop = stop if hub.interrupts_on(host) else None
        if os.environ.get(testing.AUDIO):  # проверка связки целиком: без устройства
            started(time.time())
            return testing.play(samples, rate, text, stop)
        return playback.play_marked(samples, rate, speaker, host, stop, started)

    server = Server(synthesize, play, tts.write_audio, idle_min, recognize, warm, hub)
    hub.on_interrupt = server.interrupt

    def ready(srv):
        # клиенты читают файл раз в 0.2 с как раз сейчас: подмена с повторами (Windows), ключ - сразу 0600
        models.write_json(_info_path(), {"pid": os.getpid(), "port": srv.port, "key": srv.key,
                                         "version": _version(), "worker": os.environ.get(supervisor.WORKER_ID)},
                          private=True)
        print(f"# фоновый процесс {os.getpid()}, порт {srv.port}, выход после {idle_min:g} мин простоя",
              file=sys.stderr, flush=True)

    def leaving():
        """Сторожу: выхожу сам, ping больше не отвечу - не считать зависшим и не перезапускать."""
        if supervisor.address():
            try:
                supervisor.call({"cmd": "leaving"})
            except OSError:
                pass

    try:
        server.run(ready, leaving)
    except KeyboardInterrupt:  # Ctrl+C в терминале - обычная остановка, без стектрейса
        print("# фоновый процесс остановлен", file=sys.stderr)
    finally:
        info = _read_info()
        if info and info.get("pid") == os.getpid():
            _info_path().unlink(missing_ok=True)
    return 0
