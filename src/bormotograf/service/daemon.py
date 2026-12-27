"""Фоновый процесс bormo изнутри: `bormo serve --foreground`.

Очереди озвучки и распознавания, подписки на звук (hub.py), ответы клиентам
по протоколу из server.py. Как и зачем он работает - в server.py; здесь -
то, что загружается только в самом фоновом процессе: модели, синтез,
распознавание, подписки.
"""

import functools
import json
import os
import queue
import secrets
import socket
import sys
import threading
import time

from ..client.server import (
    IDLE_MIN,
    MAX_FILE_S,
    asr_key,
    info_path,
    is_alive,
    read_info,
    runtime_version,
)
from ..core import models

REQUEST_S = 2  # столько даётся клиенту на отправку запроса
NOT_PLAYING = object()  # Server.playing_host, когда ничего не звучит
OUTBOX_MAX = 1000  # событий в очереди подписчика: больше - клиент давно не читает, соединение закрыть
MAX_REQUEST = 64 << 20  # запрос длиннее не читается: самый большой - фраза на распознавание, меньше 1 МБ
# В потоках очередей ловится и SystemExit: им модули bormo сообщают об ошибке пользователя
# ("нет голоса", "нет устройства"). Непойманный, он молча завершил бы поток очереди, и все
# следующие запросы ждали бы ответа вечно.
FAILURES = (Exception, SystemExit)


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
                    from ..system import mute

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
        client = _Subscriber(conn)
        sid = None
        try:
            sid = self._subscribe(msg, client)
            if sid is None:
                return
            client.start_writer()
            while conn.recv(1024):  # клиент ничего не шлёт, ждём закрытия
                pass
        except OSError:
            pass
        finally:
            if sid is not None:
                self.hub.unsubscribe(sid)
            client.close()
            self._touch(-1, listening=True)

    def _subscribe(self, msg, client):
        """Подписать клиента на источники из msg и ответить ему; номер подписки или None - отказ."""
        specs = [(kind, msg.get("mic") if kind == "mic" else msg.get("speaker"),
                  msg.get("ssh")) for kind in msg.get("sources") or ["mic"]]
        try:
            if msg.get("asr") and msg["asr"] not in models.ASR:  # иначе на этом падала бы каждая фраза
                raise SystemExit(f"нет модели распознавания {msg['asr']}, есть: {', '.join(models.ASR)}")
            sid, names, paths = self.hub.subscribe(specs, client.send, asr_key(msg.get("asr")), msg.get("since"),
                                                   bool(msg.get("raw")), msg.get("mic_flags") or (),
                                                   bool(msg.get("interrupt")), msg.get("voice"),
                                                   bool(msg.get("speech")))
        except SystemExit as e:
            client.answer({"ok": False, "error": str(e)})
            return None
        client.answer({"ok": True, "names": names, "paths": paths})
        return sid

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
    from ..client import supervisor

    if supervisor.address():
        try:
            supervisor.call({"cmd": "muted", "mic": key, "command": command})
        except OSError:
            pass


class _Subscriber:
    """Соединение подписчика listen: события до ответа на подписку копятся, потом идут через свою
    очередь и поток записи - клиент, который не читает (Ctrl+Z), не держит фразы остальным."""

    def __init__(self, conn):
        self.conn = conn
        self.lock = threading.Lock()
        self.held = []  # события до ответа на подписку; None - ответ ушёл, дальше - в outbox
        self.outbox = queue.Queue(maxsize=OUTBOX_MAX)

    def _write(self, event):
        self.conn.sendall((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))

    def _drop(self):
        """Клиент давно не читает: закрыть, очнувшись, он переподключится и получит пропущенное."""
        try:
            self.conn.shutdown(socket.SHUT_RDWR)  # в Linux и macOS будит recv в _listen
            if sys.platform == "win32":  # в Windows recv будит только закрытие
                self.conn.close()
        except OSError:
            pass

    def send(self, event):
        """Событие от hub: до ответа - в накопленное, после - в очередь соединения."""
        with self.lock:
            if self.held is not None:
                self.held.append(event)
                return
        try:
            self.outbox.put_nowait(event)
        except queue.Full:
            self._drop()

    def answer(self, first):
        """Ответ на подписку, затем накопленное: предупреждения, потом фразы по времени.

        Под блокировкой - только забрать накопленное: писать под ней - поток рассылки ждал бы в send()
        клиента, который не читает. Новые фразы тем временем копятся в outbox, а поток записи
        запускается после answer(), то есть они уйдут после накопленного; outbox переполнится - _drop().
        """
        with self.lock:
            events, self.held = self.held, None
        try:
            self._write(first)
            phrases = sorted((e for e in events if "t" in e), key=lambda e: e["t"])
            for event in [e for e in events if "t" not in e] + phrases:
                self._write(event)
        except OSError:
            pass

    def start_writer(self):
        threading.Thread(target=self._writer, daemon=True).start()

    def _writer(self):
        while True:
            event = self.outbox.get()
            if event is None:
                return
            try:
                self._write(event)
            except OSError:
                self._drop()  # клиент ушёл - подписку снимет _listen
                return

    def close(self):
        try:
            self.outbox.put_nowait(None)  # поток записи - закончить
        except queue.Full:
            pass  # он уже вышел или выйдет на закрытом соединении
        self.conn.close()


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


def serve(idle_min=None):
    """bormo serve --foreground: фоновый процесс в этом терминале, до Ctrl+C."""
    from ..voice import playback, tts
    from .hub import Hub

    idle_min = idle_min or float(os.environ.get("BORMO_SERVE_IDLE") or IDLE_MIN)
    current = read_info()
    if is_alive(current):
        print(f"фоновый процесс уже запущен: {current['pid']}", file=sys.stderr)
        return 0
    engines = _Engines()
    hub = Hub(engines.recognize_phrase, playback.is_echo, adopt=_adopt_captures(), embed=engines.embed)
    server = Server(engines.synthesize, _Player(hub).play, tts.write_audio, idle_min, engines.recognize,
                    engines.warm, hub)
    hub.on_interrupt = server.interrupt
    try:
        server.run(functools.partial(_ready, idle_min=idle_min), _leaving)
    except KeyboardInterrupt:  # Ctrl+C в терминале - обычная остановка, без стектрейса
        print("# фоновый процесс остановлен", file=sys.stderr)
    finally:
        info = read_info()
        if info and info.get("pid") == os.getpid():
            info_path().unlink(missing_ok=True)
    return 0


class _Engines:
    """Модели фонового процесса: синтез по голосам, распознавание по моделям, отпечатки голоса.

    Загружаются при первом обращении и держатся до выхода; с BORMO_TEST_MODELS - подмены.
    """

    def __init__(self):
        self.synths, self.recognizers, self.extractor = {}, {}, None
        self.asr_lock = threading.Lock()  # одна модель на запросы и на фразы подписок

    def synth_for(self, engine, voice=None):
        from ..core import testing
        from ..voice import tts

        key = tts.voice_key(engine, voice)  # без скорости: она - в вызове
        if key not in self.synths:
            self.synths[key] = testing.Synth() if os.environ.get(testing.MODELS) else tts.engine(*key)
        return self.synths[key]

    def synthesize(self, text, engine, voice, speed):
        synth = self.synth_for(engine, voice)
        return synth(text, speed), synth.rate

    def recognizer(self, name):
        from ..core import testing
        from ..voice import stt

        name = name or os.environ.get("BORMO_ASR") or models.DEFAULT_ASR
        if name not in self.recognizers:
            self.recognizers[name] = (testing.Recognizer(name) if os.environ.get(testing.MODELS)
                                      else stt.Recognizer(model=name))
        return self.recognizers[name]

    def recognize_phrase(self, samples, asr):
        with self.asr_lock:
            return self.recognizer(asr)(samples)

    def recognize(self, msg):
        """Ответ на recognize (звук фразы) и transcribe (короткий файл); длинный файл - LocalOnly."""
        from ..voice import audiofile, transcribe

        if msg["cmd"] == "recognize":
            import base64

            import numpy as np

            return self.recognize_phrase(np.frombuffer(base64.b64decode(msg["pcm"]), dtype="<f4"), msg.get("asr"))
        try:
            seconds = audiofile.duration(msg["path"])
        except audiofile.Unreadable:  # не звук: ошибку с именем файла скажет клиент, прочитав его сам
            raise LocalOnly from None
        if not seconds or seconds > MAX_FILE_S:  # без длительности в заголовке (webm, незакрытый mkv) - как длинный
            raise LocalOnly
        with self.asr_lock:
            return transcribe.labeled_phrases(msg["path"], self.recognizer(msg.get("asr")), me=msg.get("me") or "я",
                                              them=msg.get("them") or "собеседник",
                                              said=[tuple(x) for x in msg.get("said") or ()])

    def warm(self, kind, msg):
        if kind == "tts":
            self.synth_for("piper")
        else:
            self.recognizer(msg.get("asr"))

    def embed(self, samples):
        """Нормированный отпечаток голоса фразы (chat --voice)."""
        from ..voice import speakers

        if self.extractor is None:
            self.extractor = speakers.extractor()
        return speakers.embed(self.extractor, samples)


class _Player:
    """Воспроизведение ответа с отметками для hub: образец голоса агента и обрыв по перебиванию."""

    def __init__(self, hub):
        self.hub = hub

    def play(self, samples, rate, speaker=None, host=None, text="", stop=None):
        from ..core import testing
        from ..voice import playback

        # образец голоса агента (вычесть из микрофона) - с момента, когда звук начался: по ssh это
        # отметка помощника на той машине, когда первый кусок пришёл и заиграл
        def started(t):
            self.hub.played(samples, rate, host, start=t, text=text)

        # кусками, с проверкой stop, - только если кто-то слушает с interrupt; иначе как всегда, целиком
        stop = stop if self.hub.interrupts_on(host) else None
        if os.environ.get(testing.AUDIO):  # проверка связки целиком: без устройства
            started(time.time())
            return testing.play(samples, rate, text, stop)
        return playback.play_marked(samples, rate, speaker, host, stop, started)


def _adopt_captures():
    """Захваты звука, которые сторож держит от прежнего рабочего процесса: живые - подхватить,
    мёртвые - отпустить (их журналы удалятся, #137)."""
    from ..client import supervisor

    if not supervisor.address():
        return ()
    supervisor.watch_stdin()  # сторожа нет - выйти
    try:
        captures = supervisor.call({"cmd": "captures"})
    except OSError:
        captures = []
    for dead in (c for c in captures if not c.get("alive")):
        try:
            supervisor.call({"cmd": "release", "path": dead["path"]})
        except (OSError, KeyError):
            pass
    adopt = [c for c in captures if c.get("alive")]
    if adopt:
        print(f"# подхватываю захваты звука: {len(adopt)}", file=sys.stderr, flush=True)
    return adopt


def _ready(srv, idle_min):
    """Процесс слушает: записать адрес и ключ для клиентов."""
    from ..client import supervisor

    # клиенты читают файл раз в 0.2 с как раз сейчас: подмена с повторами (Windows), ключ - сразу 0600
    models.write_json(info_path(), {"pid": os.getpid(), "port": srv.port, "key": srv.key,
                                     "version": runtime_version(), "worker": os.environ.get(supervisor.WORKER_ID)},
                      private=True)
    print(f"# фоновый процесс {os.getpid()}, порт {srv.port}, выход после {idle_min:g} мин простоя",
          file=sys.stderr, flush=True)


def _leaving():
    """Сторожу: выхожу сам, ping больше не отвечу - не считать зависшим и не перезапускать."""
    from ..client import supervisor

    if supervisor.address():
        try:
            supervisor.call({"cmd": "leaving"})
        except OSError:
            pass
