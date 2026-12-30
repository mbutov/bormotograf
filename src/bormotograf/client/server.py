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

Здесь - клиентская часть (request, stop, status) и запуск процесса: она не
загружает numpy и модели, на этом и держится быстрый запуск `say`. Сам
процесс - в помощнике (native/bormotograf/src/serve, #235).
"""

import contextlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from ..core import fetch, models, programs

START_TIMEOUT_S = 120  # первый запуск с медленного диска бывает долгим
IDLE_MIN = 30
MAX_FILE_S = 300  # длинные файлы распознаёт сам transcribe: не занимать очередь надолго
STOP_WAIT_S = 15  # serve --stop: столько ждать, пока процесс доиграет принятое, потом - остановить
RELAY_S = 0.5  # пока ждёт ответа, клиент так часто смотрит журнал процесса
# столько фоновый процесс может открывать одно устройство: Limits.open в serve/mod.rs, закрытие захвата
# (до 5 с) и вторая попытка вдвое дольше; клиент ждёт первую строку дольше, иначе ошибка
# "устройство не открылось" до него не доходит (#133)
OPEN_WAIT_S = 60


def info_path():
    """Адрес, ключ, номер и версия фонового процесса: server.json в каталоге bormotograf."""
    return models.home() / "server.json"


def log_path():
    """Журнал фонового процесса: server.log в каталоге bormotograf."""
    return models.home() / "server.log"


def runtime_version():
    """Версия bormo и отпечаток окружения: после обновления или установки
    torch для Silero старый процесс уступает место новому."""
    import hashlib

    from .. import PACKAGE_DIR, installed_version

    packages = PACKAGE_DIR.parent  # site-packages окружения bormo
    try:
        names = sorted(p.name for p in packages.iterdir() if p.name.endswith(".dist-info"))
    except OSError:
        names = []
    return f"{installed_version()} {hashlib.sha1(' '.join(names).encode()).hexdigest()[:12]}"


def read_info():
    """Содержимое server.json или None: процесс не запускался или файл испорчен."""
    try:
        return json.loads(info_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class Relay:
    """Строки журнала фонового процесса о загрузке моделей и о запросе macOS, без ответа на который
    звук не начнётся (choose.rs, #255), - в stderr клиента.

    Только они: ответ на say и так приходит после воспроизведения, и общее
    "процесс ещё работает" появлялось бы на каждой длинной фразе. Журнал
    читается с места, где он кончался при создании Relay.
    """

    SHOWN = re.compile(r"скачиваю |\s+\d+ / \d+ МБ$|# Hugging Face недоступен|# .*в кэш Hugging Face"
                       r"|# эту модель уже скачивает|# macOS ждёт ответа на запрос")

    def __init__(self, path=None, stream=None):
        self.path = Path(path or log_path())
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
            if self.SHOWN.match(line):
                print(line, file=self.stream, flush=True)


class ConnectionLost(ConnectionError):
    """Запрос ушёл, а соединение оборвалось до ответа: процесс мог успеть его начать (say)."""


def _call(info, message, timeout=None, relay=None):
    """Отправить запрос и дождаться ответа. Ошибка соединения - OSError, обрыв после отправки -
    ConnectionLost.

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
            except ConnectionError as e:
                raise ConnectionLost(str(e)) from e
            if not chunk:
                raise ConnectionLost("фоновый процесс закрыл соединение")
            data += chunk
    return json.loads(data)


def is_alive(info):
    """Фоновый процесс из info (read_info) отвечает на ping."""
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


def supervisor_command(idle_min=None):
    """Команда сторожа: он запустит рабочий процесс и будет за ним следить."""
    from ..system import native

    return [str(native.required()), "supervise", "--home", str(models.home()),
            "--journals", str(models.journals()), "--", *worker_command(idle_min)]


def idle_minutes(idle_min=None):
    """Через сколько минут без работы выйти: --idle, BORMO_SERVE_IDLE или IDLE_MIN."""
    return idle_min or float(os.environ.get("BORMO_SERVE_IDLE") or IDLE_MIN)


def worker_command(idle_min=None):
    """Команда самого фонового процесса."""
    from ..system import native

    silero = json.dumps(programs.python("bormotograf.voice.silero"))
    return [str(native.required()), "serve", "--version", runtime_version(), "--library", str(native.library()),
            "--silero", silero, "--journals", str(models.journals()), "--idle", f"{idle_minutes(idle_min):g}"]


def foreground(idle_min=None):
    """bormo serve --foreground: фоновый процесс в этом терминале, до Ctrl+C."""
    from ..system import native

    command = native.hosted(worker_command(idle_min))
    with subprocess.Popen(command, stdin=subprocess.PIPE, env=fetch.environment()) as process:
        try:
            return process.wait()
        except KeyboardInterrupt:  # обычная остановка, без стектрейса
            process.stdin.close()
            process.wait()
            print("# фоновый процесс остановлен", file=sys.stderr)
            return 0


def _spawn(idle_min=None):
    from ..system import native

    trim(log_path())
    # в macOS микрофон и звук выхода - с разрешения Бормотограф.app, а не терминала (#110)
    cmd = native.hosted(supervisor_command(idle_min))
    env = {**fetch.environment(), "BORMO_NO_UPDATE_CHECK": "1"}
    # устройства и модель распознавания каждая команда называет сама: иначе `chat --asr ru`,
    # запустивший фоновый процесс, сменил бы модель по умолчанию всем следующим клиентам
    for name in ("BORMO_MIC", "BORMO_SPEAKER", "BORMO_ASR"):
        env.pop(name, None)
    # у процесса своя копия дескриптора: здесь лог закрывается сразу (в Windows открытый файл не удалить)
    with open(log_path(), "a", encoding="utf-8") as log:
        if sys.platform == "win32":
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env, creationflags=flags)
        else:
            # сторож - не потомок клиента: промежуточный sh запускает его в фоне и сразу выходит.
            # Иначе убийство дерева процессов клиента (так останавливает фоновые задачи Claude Code)
            # уносило сторожа и обрывало звучащий ответ (#225); своя сессия - от сигналов терминала
            launcher = subprocess.Popen(["/bin/sh", "-c", '"$@" &', "sh", *cmd], stdin=subprocess.DEVNULL,
                                        stdout=log, stderr=log, env=env, start_new_session=True)
            launcher.wait()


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
    return _why or f"# фоновый процесс не запустился, см. {log_path()}"


def _subscribers(info):
    """Сколько клиентов слушают фразы у процесса; старый (до счёта подписок) - сколько запросов в работе."""
    try:
        answer = _call(info, {"cmd": "ping"}, timeout=5)
    except (OSError, ValueError):
        return 0
    return answer["listening"] if "listening" in answer else answer.get("queued", 0)


def _connect(idle_min=None):
    """Данные живого процесса текущей версии; при необходимости запустить его."""
    global _gave_up
    if _gave_up:
        return None
    info = read_info()
    if is_alive(info):
        if info.get("version") == runtime_version():
            return info
        if not _retire(info):
            return None
    info = _start_and_wait(idle_min)
    _gave_up = info is None
    return info


def _retire(info):
    """Процесс другой версии уступает место этой; False - он занят слушателями, работать без него."""
    global _gave_up, _why
    busy = _subscribers(info)
    if busy:  # live на звонке или chat у другой версии bormo не обрывать: эта команда - без него
        _gave_up = True
        _why = (f"# фоновый процесс другой версии bormo ({info.get('version', '?').split()[0]}) "
                f"слушает для {busy} клиентов, работаю без него")
        return False
    try:  # после обновления bormo старый процесс уступает место новому (и сторож с ним)
        _call(info, {"cmd": "stop"}, timeout=30)
    except (OSError, ValueError):
        pass
    return True


def _start_and_wait(idle_min):
    """Запустить сторожа (если его нет) и ждать рабочий процесс текущей версии; None - не дождались."""
    lock = _SpawnLock()
    spawned = seen = False
    deadline = time.time() + START_TIMEOUT_S
    relay = Relay()
    try:
        while time.time() < deadline:
            info = read_info()
            if info and info.get("version") == runtime_version() and is_alive(info):
                return info
            relay.poll()
            if not spawned and not _supervisor_alive():  # сторожа нет - запустить, иначе ждать его рабочего
                if lock.take():
                    _spawn(idle_min)
                    spawned = True
                    relay = Relay()  # _spawn обрезает журнал
            elif spawned:
                alive = _supervisor_alive()
                seen = seen or alive
                if seen and not alive:  # сторож сдался (рабочий процесс падает снова и снова): ждать нечего
                    return None
            time.sleep(0.2)
        return None
    finally:
        lock.release()


class _SpawnLock:
    """Отметка server.lock: из одновременных команд фоновый процесс запускает одна."""

    def __init__(self):
        self.path = models.home() / "server.lock"
        self.owner = False

    def take(self):
        """Взять отметку; False - её держит другая команда, пусть запускает она."""
        if self.owner:
            return True
        try:
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            self.owner = True
        except FileExistsError:  # запускает другой say; зависшую отметку не ждём дольше таймаута
            try:
                self.owner = time.time() - self.path.stat().st_mtime > START_TIMEOUT_S
            except OSError:  # тот say как раз закончил и убрал отметку
                return False
            if self.owner:
                self.path.touch()
        return self.owner

    def release(self):
        if self.owner:
            self.path.unlink(missing_ok=True)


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
    except ConnectionLost:
        if message.get("cmd") == "say":  # заново с начала фраза прозвучала бы дважды (#225)
            raise SystemExit("ответ оборван: фоновый процесс завершился посреди фразы") from None
        return None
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
# Та же фраза, распознанная новым рабочим процессом, начинается не ровно тогда же: отметок часов в журнале
# уже больше. Две разные фразы так близко не начинаются (#270)
SAME_PHRASE_S = 0.3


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
                if who in last and event["t"] <= last[who] + SAME_PHRASE_S:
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
    """Распознавание фраз `chat` в фоновом процессе; без него - своя модель.

    local() даёт свою модель: её загружают, только если фонового процесса нет или он пропал.
    """

    def __init__(self, local, asr=None):
        self.asr = asr
        self.make_local = local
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
            self.local = self.make_local()
        return self.local(audio)


def stop(quiet=False):
    """Остановить фоновый процесс и дождаться, пока он перестанет отвечать."""
    info = read_info()
    if not is_alive(info):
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
    info = read_info()
    if not is_alive(info):
        print("фоновый процесс не запущен")
        return 1
    answer = _call(info, {"cmd": "ping"}, timeout=5)
    print(f"фоновый процесс {info['pid']}, bormotograf {info['version'].split()[0]}, порт {info['port']}, "
          f"запросов в работе {answer.get('queued', 0)}, слушают {answer.get('listening', 0)}, "
          f"выход после {answer.get('idle_min')} мин простоя")
    return 0


def start(idle_min=None):
    """bormo serve: запустить фоновый процесс отдельно от терминала и вернуть консоль."""
    current = read_info()
    if is_alive(current) and current.get("version") == runtime_version():
        print(f"фоновый процесс уже запущен: {current['pid']}, порт {current['port']}", file=sys.stderr)
        return 0
    info = _connect(idle_min)
    if not info:
        print(_why.lstrip("# ") + "; заменить его - bormo serve --stop, потом bormo serve" if _why
              else f"фоновый процесс не запустился, журнал: {log_path()}", file=sys.stderr)
        return 1
    print(f"фоновый процесс {info['pid']} запущен, порт {info['port']}, выход после "
          f"{idle_minutes(idle_min):g} мин простоя; "
          f"остановить - bormo serve --stop", file=sys.stderr)
    return 0
