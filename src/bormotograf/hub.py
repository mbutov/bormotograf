"""Звук в фоновом процессе: подписки, журналы захвата, фразы, отсев эха.

`bormo chat` и `bormo live` не открывают устройства сами, а подписываются в
фоновом процессе (`bormo serve`) на источники:

* `mic` - микрофон (`--mic`, или микрофон другой машины по `--ssh`);
* `out` - то, что играет на выходе (`--speaker`), то есть собеседник.

Устройство открывает отдельный процесс захвата (capture.py) и пишет кадры в
журнал (journal.py); здесь журнал читается, режется на фразы, фразы
распознаются по одной и рассылаются подписчикам источника. Процесс захвата
запускается при первом подписчике и останавливается после последнего:
микрофон не слушается, пока его никто не просил. Позиция чтения записывается
в журнал (state.json): следующий рабочий процесс сможет продолжить с неё.

Эхо собеседника: без наушников звук выхода из динамиков попадает в микрофон.
Если на той же машине слушается и выход, микрофон перед нарезкой на фразы
проходит через подавитель эха WebRTC AEC3 (пакет livekit): звук выхода берётся
из его журнала по общим часам и вычитается. Речь пользователя поверх
собеседника при этом остаётся, а не выбрасывается вместе с эхом.

Отсев, до распознавания:

* фраза, больше чем наполовину пришедшаяся на воспроизведение `say`, -
  голос агента (из динамиков в микрофон и на выход);
* фраза очищенного микрофона тише звука выхода больше чем на
  AEC_RESIDUAL_DB - остаток эха (на записи с роликом в динамиках остатки
  были на 28-32 дБ тише выхода, речь пользователя - на 11-19 дБ);
* без подавителя - фраза микрофона, чья громкость повторяет звук выхода с
  задержкой до ECHO_LAG_S (правило расшифровки записи по дорожкам).

Процессы захвата, распознавание и проверка воспроизведения подменяются в
тестах.
"""

import collections
import json
import queue
import subprocess
import sys
import threading
import time
import uuid

import numpy as np

from . import journal, stt

POLL_S = 0.03
START_TIMEOUT_S = 10  # устройство не открылось за это время - ошибка
AEC_HOLD_S = 0.3  # микрофон обрабатывается с этой задержкой: журнал выхода должен успеть дописаться
AEC_FRAME = 160  # подавитель работает кадрами по 10 мс
AEC_RESIDUAL_DB = -22.0
QUIET_DB = -50.0  # выход тише - собеседник молчит, сравнивать не с чем


def level_db(samples):
    return 10 * np.log10(np.mean(np.asarray(samples, dtype=np.float64) ** 2) + 1e-12)


class EchoCanceller:
    """WebRTC AEC3: вычитает звук выхода (ref) из микрофона, кадры по 10 мс."""

    def __init__(self):
        from livekit import rtc

        self.rtc = rtc
        self.apm = rtc.AudioProcessingModule(echo_cancellation=True, high_pass_filter=True)

    def _frame(self, x):
        pcm = (np.clip(x, -1, 1) * 32767).astype(np.int16)
        return self.rtc.AudioFrame(pcm.tobytes(), stt.RATE, 1, AEC_FRAME)

    def process(self, mic, ref):
        out = np.empty(len(mic), dtype=np.float32)
        for k in range(0, len(mic) - AEC_FRAME + 1, AEC_FRAME):
            self.apm.process_reverse_stream(self._frame(ref[k:k + AEC_FRAME]))
            frame = self._frame(mic[k:k + AEC_FRAME])
            self.apm.process_stream(frame)
            out[k:k + AEC_FRAME] = np.frombuffer(bytes(frame.data), dtype=np.int16) / 32768
        return out


def default_canceller():
    """Подавитель эха, если пакет livekit есть; иначе None - отсев по похожести громкости."""
    try:
        import livekit.rtc  # noqa: F401
    except ImportError:
        return None
    return EchoCanceller


class Capture:
    """Процесс захвата: закрытый stdin - сигнал закончить."""

    def __init__(self, kind, spec, host, path):
        cmd = [sys.executable, "-m", "bormotograf.capture", kind, str(path)]
        if spec:
            cmd += ["--spec", spec]
        if host:
            cmd += ["--ssh", host]
        flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, **flags)

    def alive(self):
        return self.proc.poll() is None

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(5)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()


class SupervisedCapture:
    """Процесс захвата у сторожа: переживает падение рабочего процесса."""

    def __init__(self, kind, spec, host, path, adopt=False):
        from . import supervisor

        self.sv, self.path = supervisor, str(path)
        if not adopt:
            supervisor.call({"cmd": "capture", "kind": kind, "spec": spec, "host": host, "path": self.path})

    def alive(self):
        try:
            return any(c["path"] == self.path and c["alive"] for c in self.sv.call({"cmd": "captures"}))
        except OSError:
            return False

    def close(self):
        try:
            self.sv.call({"cmd": "release", "path": self.path})
        except OSError:
            pass


def default_capture():
    """Захват у сторожа, если рабочий процесс запущен им; иначе свой процесс захвата."""
    from . import supervisor

    return SupervisedCapture if supervisor.address() else Capture


DEBUG = bool(__import__("os").environ.get("BORMO_DEBUG"))


def debug(*args):
    if DEBUG:
        print("# hub:", *args, file=sys.stderr, flush=True)


RECENT = 300  # столько последних фраз источника помнить: переподключившемуся клиенту
ADOPT_GRACE_S = 60  # подхваченный захват без подписчиков столько ждёт переподключения


class Source:
    """Один источник: процесс захвата, чтение его журнала, нарезка на фразы."""

    def __init__(self, hub, key, path=None):
        self.hub, self.key, self.kind = hub, key, key[0]
        adopted = path is not None
        self.path = journal.root() / f"{self.kind}-{uuid.uuid4().hex[:8]}" if path is None else journal.Path(path)
        self.reader = journal.Reader(self.path, self._saved_position() if adopted else 0, stt.RATE)
        if adopted:
            self.reader.clock_offset = 0
            self.capture = SupervisedCapture(*key, self.path, adopt=True)
        else:
            self.capture = hub.start_capture(*key, self.path)
        self.recent = collections.deque(maxlen=RECENT)
        self.inflight = {}  # фраза отрезана, но ещё не отдана: номер -> её первый сэмпл журнала
        self.inflight_lock = threading.Lock()
        self.serial = 0
        self.safe = self.reader.position  # с этого сэмпла начать новому рабочему: ничего не потеряется
        self.stop = threading.Event()
        self.name = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _saved_position(self):
        try:
            return int(json.loads((self.path / "state.json").read_text(encoding="utf-8"))["position"])
        except (OSError, ValueError, KeyError):
            return 0

    def wait_ready(self):
        """Имя устройства, когда захват начался; ошибка устройства - SystemExit."""
        deadline = time.time() + START_TIMEOUT_S
        while time.time() < deadline:
            error = self.reader.error()
            if error:
                raise SystemExit(error)
            if self.reader.started():
                self.name = self.reader.info().get("name") or self.kind
                return self.name
            if not self.capture.alive():
                raise SystemExit(self.reader.error() or "процесс захвата звука завершился")
            time.sleep(POLL_S)
        raise SystemExit(f"устройство {self.kind} не открылось за {START_TIMEOUT_S} с")

    def _run(self):
        try:
            self._read_loop()
        except Exception as e:  # noqa: BLE001 - не умирать молча: клиенты ждали бы фраз вечно
            import traceback

            traceback.print_exc()
            self.hub.source_failed(self, f"ошибка обработки звука {self.kind}: {type(e).__name__}: {e}")

    def _read_loop(self):
        seg = stt.Segmenter(self._phrase, clock=lambda: self.reader.time_of(self.reader.position))
        buf = np.zeros(0, dtype=np.float32)  # в частоте stt.RATE
        canceller, paired = None, None
        while not self.stop.is_set():
            data = self.reader.read()
            if len(data) == 0:
                error = self.reader.error()
                if error or not self.capture.alive():
                    self.hub.source_failed(self, error or "процесс захвата звука завершился")
                    return
                time.sleep(POLL_S)
                continue
            buf = np.concatenate([buf, data])
            out = self.hub.paired_out(self) if self.kind == "mic" else None
            if out is not paired:  # выход начали или перестали слушать
                paired = out
                canceller = self.hub.echo_canceller() if out and self.hub.echo_canceller else None
                self.ref = journal.Reader(out.path, rate=stt.RATE) if canceller else None
            self.aec = canceller is not None
            usable = len(buf) - (int(AEC_HOLD_S * stt.RATE) if canceller else 0)
            whole = max(usable, 0) // stt.FRAME * stt.FRAME
            if whole == 0:
                continue
            factor = self.reader.factor  # данные прочитаны - частота журнала известна
            start = self.reader.position - len(buf) * factor  # сэмпл журнала у buf[0]
            chunk = buf[:whole]
            if canceller:
                t0 = self.reader.time_of(start)
                ref = self.ref.audio(t0, t0 + whole / stt.RATE)
                ref = np.pad(ref, (0, max(whole - len(ref), 0)))[:whole]
                chunk = canceller.process(chunk, ref)
            for i in range(0, whole, stt.FRAME):
                end_index = start + (i + stt.FRAME) * factor
                seg.clock = lambda idx=end_index: self.reader.time_of(idx)
                self.frame_end = end_index
                seg.push(chunk[i:i + stt.FRAME])
            buf = buf[whole:]
            # ещё не отрезанная фраза (кадры у нарезчика) и необработанный хвост - тоже не отданы
            self.safe = self.reader.position - (len(buf) + len(seg.frames) * stt.FRAME) * factor
            self.save_state()
        seg.flush()

    def _phrase(self, started, samples):
        first = getattr(self, "frame_end", self.reader.position) - len(samples) * self.reader.factor
        with self.inflight_lock:
            self.serial += 1
            serial = self.serial
            self.inflight[serial] = first
        debug(f"{self.kind}: фраза {serial} отрезана, сэмплы {first}..{getattr(self, 'frame_end', '?')}, t={started:.2f}")
        self.hub.phrases.put((self, started, samples, getattr(self, "aec", False), serial))

    def done(self, serial):
        """Фраза отдана (или отброшена): позиция для нового рабочего может уйти дальше."""
        with self.inflight_lock:
            self.inflight.pop(serial, None)
        self.save_state()

    def save_state(self):
        """Позиция, с которой новый рабочий процесс начнёт без потерь: до самой ранней неотданной фразы."""
        with self.inflight_lock:
            position = min([self.safe, *self.inflight.values()])
        try:
            (self.path / "state.json").write_text(json.dumps({"position": max(position, 0)}), encoding="utf-8")
        except OSError:
            pass

    def close(self):
        self.stop.set()
        self.capture.close()
        if self.thread.is_alive():
            self.thread.join(2)
        from . import models

        models.remove_tree(self.path)  # звук разговора не храним


class Hub:
    """Подписки на источники звука и рассылка распознанных фраз.

    recognize(samples, asr) -> текст; is_playback(start, end) -> фраза пришлась
    на воспроизведение say; start_capture(kind, spec, host, path) -> объект с
    alive() и close().
    """

    def __init__(self, recognize, is_playback, start_capture=None, echo_canceller="default", adopt=()):
        """adopt - захваты, которые уже идут у сторожа (после перезапуска рабочего процесса)."""
        self.recognize, self.is_playback = recognize, is_playback
        self.start_capture = start_capture or default_capture()
        self.echo_canceller = default_canceller() if echo_canceller == "default" else echo_canceller
        self.lock = threading.Lock()
        self.sources = {}  # ключ -> Source
        self.subscribers = {}  # ключ -> {id подписки: (send, asr)}
        self.orphans = {}  # ключ -> до какого времени ждать подписчиков
        self.raw = {}  # id подписки записи -> send: ей только сказать, что процесс остановлен
        self.phrases = queue.Queue()
        self.ids = 0
        threading.Thread(target=self._worker, daemon=True).start()
        for desc in adopt:
            key = (desc["kind"], desc.get("spec"), desc.get("host"))
            source = Source(self, key, desc["path"])
            debug(f"{key[0]}: подхвачен с сэмпла {source.reader.position}")
            source.name = source.reader.info().get("name") or key[0]
            self.sources[key] = source
            self.orphans[key] = time.time() + ADOPT_GRACE_S
            source.thread.start()
        threading.Thread(target=self._reap, daemon=True).start()

    def _reap(self):
        """Подхваченные захваты, к которым никто не вернулся, - закрыть."""
        while True:
            time.sleep(1)
            closing = []
            with self.lock:
                for key, deadline in list(self.orphans.items()):
                    if key in self.subscribers:
                        del self.orphans[key]
                    elif time.time() > deadline:
                        del self.orphans[key]
                        source = self.sources.pop(key, None)
                        if source:
                            closing.append(source)
            for source in closing:
                source.close()

    def subscribe(self, specs, send, asr=None, since=None, raw=False):
        """specs: [(kind, spec, host)]; send(dict) - в соединение клиента; since - время
        последней полученной фразы: переподключившемуся клиенту прислать пропущенные.

        raw - нужен только звук (запись звонка): фразы такому подписчику не
        распознаются и не шлются, источник просто держится открытым.

        Возвращает id подписки, имена устройств и пути журналов; ошибка устройства - SystemExit.
        """
        with self.lock:
            self.ids += 1
            sid = self.ids
        names, paths = {}, {}
        try:
            for key in specs:
                with self.lock:
                    source = self.sources.get(key)
                    fresh = source is None
                    if fresh:
                        source = Source(self, key)
                        self.sources[key] = source
                    self.subscribers.setdefault(key, {})[sid] = (None if raw else send, asr)
                    if raw:
                        self.raw[sid] = send
                    missed = [e for e in source.recent if since is not None and e["t"] > since]
                if fresh:
                    source.wait_ready()
                    source.thread.start()
                names[key[0]] = source.name or key[0]
                paths[key[0]] = str(source.path)
                if since is not None and asr is None and not raw:
                    debug(f"{key[0]}: подписка since={since:.2f}, пропущено {len(missed)}")
                    for event in missed:
                        send(event)
        except BaseException:
            self.unsubscribe(sid)
            raise
        return sid, names, paths

    def unsubscribe(self, sid):
        closing = []
        with self.lock:
            self.raw.pop(sid, None)
            for key in list(self.subscribers):
                self.subscribers[key].pop(sid, None)
                if not self.subscribers[key]:
                    del self.subscribers[key]
                    source = self.sources.pop(key, None)
                    if source:
                        closing.append(source)
        for source in closing:  # устройство закрывается: больше никто не слушает
            source.close()

    def listening(self):
        with self.lock:
            return bool(self.subscribers)

    def close(self, reason=None):
        """Закрыть всё; reason - сказать подписчикам, почему (им не переподключаться)."""
        with self.lock:
            sources = list(self.sources.values())
            targets = [send for subs in self.subscribers.values() for send, _ in subs.values() if send]
            targets += list(self.raw.values())
            self.raw.clear()
            self.sources.clear()
            self.subscribers.clear()
        if reason:
            for send in targets:
                send({"error": reason, "stopped": True})
        for source in sources:
            source.close()

    def source_failed(self, source, error):
        with self.lock:
            targets = list(self.subscribers.get(source.key, {}).values())
            if self.sources.get(source.key) is source:
                del self.sources[source.key]
        for send, _ in targets:
            if send:
                send({"error": error})
        source.capture.close()
        from . import models

        models.remove_tree(source.path)

    def paired_out(self, mic):
        """Источник выхода той же машины, что микрофон (для подавителя эха)."""
        with self.lock:
            for source in self.sources.values():
                if source.kind == "out" and source.key[2] == mic.key[2]:
                    return source
        return None

    def _echo_of_out(self, source, started, samples, aec):
        """Фраза микрофона - эхо собеседника из динамиков."""
        from .transcribe import ECHO_ENVELOPE, echo_similarity

        out = self.paired_out(source)
        if out is None:
            return False
        end = started + len(samples) / stt.RATE
        reference = journal.Reader(out.path, rate=stt.RATE).audio(started, end)  # своё чтение: у потока выхода своя позиция
        if aec:  # микрофон уже очищен: остаток эха - намного тише выхода
            out_db = level_db(reference)
            return out_db > QUIET_DB and level_db(samples) - out_db < AEC_RESIDUAL_DB
        return echo_similarity(samples, reference) > ECHO_ENVELOPE

    def _worker(self):
        while True:
            source, started, samples, aec, serial = self.phrases.get()
            end = started + len(samples) / stt.RATE
            try:
                if self.is_playback(started, end):
                    continue
                if source.kind == "mic" and self._echo_of_out(source, started, samples, aec):
                    continue
                with self.lock:
                    subs = self.subscribers.get(source.key, {})
                    raw_only = bool(subs) and not any(send for send, _ in subs.values())
                if raw_only:
                    continue  # слушает только запись: распознавать некому
                texts = {None: self.recognize(samples, None)}  # и для памяти недавних фраз
                # подписчики - после распознавания (оно бывает долгим) и вместе с записью в
                # память: переподключившийся клиент получит фразу ровно один раз
                with self.lock:
                    targets = [t for t in self.subscribers.get(source.key, {}).values() if t[0]]
                    if texts[None]:
                        source.recent.append({"t": started, "who": source.kind, "text": texts[None]})
                for send, asr in targets:
                    if asr not in texts:
                        texts[asr] = self.recognize(samples, asr)
                    if texts[asr]:
                        send({"t": started, "who": source.kind, "text": texts[asr]})
                debug(f"{source.kind}: фраза {serial} отдана {len(targets)} подписчикам: {texts}")
            except Exception as e:  # noqa: BLE001 - одна фраза не должна остановить остальные
                print(f"# фраза {source.kind}: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            finally:
                source.done(serial)


def open_device(kind, spec=None, host=None):
    """Настоящие устройства (в процессе захвата): имя и функция stop -> кадры."""
    from . import audio

    rate, block = journal.CAPTURE_RATE, journal.CAPTURE_RATE * stt.FRAME // stt.RATE
    if host:
        name = host if kind == "mic" else f"{host}: выход"
        return name, lambda stop: audio.ssh_frames(host, stop, output=kind == "out", rate=rate, block=block)
    device = audio.microphone(spec) if kind == "mic" else audio.loopback(spec)
    return device.name, lambda stop: audio.frames(device, stop, rate=rate, block=block)
