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

import json
import queue
import shutil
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
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)

    def alive(self):
        return self.proc.poll() is None

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(5)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()


class Source:
    """Один источник: процесс захвата, чтение его журнала, нарезка на фразы."""

    def __init__(self, hub, key):
        self.hub, self.key, self.kind = hub, key, key[0]
        self.path = journal.root() / f"{self.kind}-{uuid.uuid4().hex[:8]}"
        self.reader = journal.Reader(self.path)
        self.capture = hub.start_capture(*key, self.path)
        self.stop = threading.Event()
        self.name = None
        self.thread = threading.Thread(target=self._run, daemon=True)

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
        seg = stt.Segmenter(self._phrase, clock=lambda: self.reader.time_of(self.reader.position))
        buf = np.zeros(0, dtype=np.float32)
        start = self.reader.position  # номер сэмпла журнала у buf[0]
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
                self.ref = journal.Reader(out.path) if canceller else None
            self.aec = canceller is not None
            usable = len(buf) - (int(AEC_HOLD_S * stt.RATE) if canceller else 0)
            whole = max(usable, 0) // stt.FRAME * stt.FRAME
            if whole == 0:
                continue
            chunk = buf[:whole]
            if canceller:
                t0 = self.reader.time_of(start)
                ref = self.ref.audio(t0, t0 + whole / stt.RATE)
                ref = np.pad(ref, (0, max(whole - len(ref), 0)))[:whole]
                chunk = canceller.process(chunk, ref)
            for i in range(0, whole, stt.FRAME):
                end_index = start + i + stt.FRAME
                seg.clock = lambda idx=end_index: self.reader.time_of(idx)
                seg.push(chunk[i:i + stt.FRAME])
            buf, start = buf[whole:], start + whole
            self.save_state()
        seg.flush()

    def _phrase(self, started, samples):
        self.hub.phrases.put((self, started, samples, getattr(self, "aec", False)))

    def save_state(self):
        try:
            (self.path / "state.json").write_text(json.dumps({"position": self.reader.position}), encoding="utf-8")
        except OSError:
            pass

    def close(self):
        self.stop.set()
        self.capture.close()
        if self.thread.is_alive():
            self.thread.join(2)
        shutil.rmtree(self.path, ignore_errors=True)  # звук разговора не храним


class Hub:
    """Подписки на источники звука и рассылка распознанных фраз.

    recognize(samples, asr) -> текст; is_playback(start, end) -> фраза пришлась
    на воспроизведение say; start_capture(kind, spec, host, path) -> объект с
    alive() и close().
    """

    def __init__(self, recognize, is_playback, start_capture=Capture, echo_canceller="default"):
        self.recognize, self.is_playback, self.start_capture = recognize, is_playback, start_capture
        self.echo_canceller = default_canceller() if echo_canceller == "default" else echo_canceller
        self.lock = threading.Lock()
        self.sources = {}  # ключ -> Source
        self.subscribers = {}  # ключ -> {id подписки: (send, asr)}
        self.phrases = queue.Queue()
        self.ids = 0
        threading.Thread(target=self._worker, daemon=True).start()

    def subscribe(self, specs, send, asr=None):
        """specs: [(kind, spec, host)]; send(dict) - в соединение клиента.

        Возвращает id подписки и имена устройств; ошибка устройства - SystemExit.
        """
        with self.lock:
            self.ids += 1
            sid = self.ids
        names = {}
        try:
            for key in specs:
                with self.lock:
                    source = self.sources.get(key)
                    fresh = source is None
                    if fresh:
                        source = Source(self, key)
                        self.sources[key] = source
                    self.subscribers.setdefault(key, {})[sid] = (send, asr)
                if fresh:
                    source.wait_ready()
                    source.thread.start()
                names[key[0]] = source.name or key[0]
        except BaseException:
            self.unsubscribe(sid)
            raise
        return sid, names

    def unsubscribe(self, sid):
        closing = []
        with self.lock:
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

    def close(self):
        with self.lock:
            sources = list(self.sources.values())
            self.sources.clear()
            self.subscribers.clear()
        for source in sources:
            source.close()

    def source_failed(self, source, error):
        with self.lock:
            targets = list(self.subscribers.get(source.key, {}).values())
            if self.sources.get(source.key) is source:
                del self.sources[source.key]
        for send, _ in targets:
            send({"error": error})
        source.capture.close()
        shutil.rmtree(source.path, ignore_errors=True)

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
        reference = journal.Reader(out.path).audio(started, end)  # своё чтение: у потока выхода своя позиция
        if aec:  # микрофон уже очищен: остаток эха - намного тише выхода
            out_db = level_db(reference)
            return out_db > QUIET_DB and level_db(samples) - out_db < AEC_RESIDUAL_DB
        return echo_similarity(samples, reference) > ECHO_ENVELOPE

    def _worker(self):
        while True:
            source, started, samples, aec = self.phrases.get()
            end = started + len(samples) / stt.RATE
            try:
                if self.is_playback(started, end):
                    continue
                if source.kind == "mic" and self._echo_of_out(source, started, samples, aec):
                    continue
                with self.lock:
                    targets = list(self.subscribers.get(source.key, {}).values())
                texts = {}
                for send, asr in targets:
                    if asr not in texts:
                        texts[asr] = self.recognize(samples, asr)
                    if texts[asr]:
                        send({"t": started, "who": source.kind, "text": texts[asr]})
            except Exception as e:  # noqa: BLE001 - одна фраза не должна остановить остальные
                print(f"# фраза {source.kind}: {type(e).__name__}: {e}", file=sys.stderr, flush=True)


def open_device(kind, spec=None, host=None):
    """Настоящие устройства (в процессе захвата): имя и функция stop -> кадры."""
    from . import audio

    if host:
        name = host if kind == "mic" else f"{host}: выход"
        return name, lambda stop: audio.ssh_frames(host, stop, output=kind == "out")
    device = audio.microphone(spec) if kind == "mic" else audio.loopback(spec)
    return device.name, lambda stop: audio.frames(device, stop)
