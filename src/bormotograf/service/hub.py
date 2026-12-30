"""Звук в фоновом процессе: подписки, журналы захвата, фразы, отсев эха.

`bormo chat` и `bormo live` не открывают устройства сами, а подписываются в
фоновом процессе (`bormo serve`) на источники:

* `mic` - микрофон (`--mic`, или микрофон другой машины по `--ssh`);
* `out` - то, что играет на выходе (`--speaker`), то есть собеседник.

Устройство открывает отдельный процесс захвата (помощник, `bormotograf capture`) и
пишет звук в журнал (journal.py). Журнал читает другой процесс помощника, разбор
(`bormotograf ear`, ear.py): вычитает эхо, режет звук на фразы и отдаёт их сюда. Здесь
фразы распознаются по одной и рассылаются подписчикам источника. Процесс захвата
запускается при первом подписчике и останавливается после последнего:
микрофон не слушается, пока его никто не просил. Позиция чтения записывается
в журнал (state.json): следующий рабочий процесс сможет продолжить с неё.

Эхо собеседника: без наушников звук выхода из динамиков попадает в микрофон.
Если на той же машине слушается и выход, разбор микрофона вычитает его звук
подавителем эха WebRTC AEC3. Речь пользователя поверх собеседника при этом
остаётся, а не выбрасывается вместе с эхом.

Голос агента: фоновый процесс сам играет ответы `say`, помнит их звук (echo.Said) и
отдаёт разбору. Если выход не слушается (`chat`), микрофон очищается от них тем же
подавителем, и пользователь, перебивший агента, остаётся слышен.

Отсев, до распознавания:

* фраза, в которой после подавителя остался только остаток вычтенного звука, - решает
  разбор (native/bormotograf/src/ear/residual.rs);
* фраза, больше чем наполовину пришедшаяся на воспроизведение `say`, если голос агента
  из микрофона не вычитался для перебивания, - голос агента (из динамиков в микрофон и на выход).

После распознавания: фраза микрофона во время ответа, почти целиком из слов
этого ответа, - его начало, которое подавитель не успел вычесть.

По просьбе подписчика (`chat`):

* interrupt - пользователь заговорил, пока агент отвечает, - ответ
  обрывается (Hub.on_interrupt): подавителю не приходится разделять двойную
  речь, при которой он глушит и пользователя (ear/barge.rs);
* voice - только фразы голосом этого человека из справочника голосов: речь
  коллег рядом агенту не уходит (VOICE_THRESHOLD);
* флаги микрофона (часть ключа источника, свой захват): raw - микрофон
  Windows без обработки драйвера, typing - стук клавиш не продлевает фразу.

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

from ..core import models
from ..system import journal
from ..voice import echo, stt
from .ear import Ear

POLL_S = 0.03
CONTROL_S = 0.1  # проверять захват и разбор и менять, что нужно от источника, - с такой паузой
EAR_RETRY_S = 10  # разбор упал, проработав меньше, - ошибка источника, дольше - запустить заново
START_TIMEOUT_S = 10  # устройство не открылось за это время - захват заново, ждать вдвое дольше, потом ошибка
READY_WAIT_S = 50  # вторая подписка ждёт, пока первая откроет устройство: дольше двух попыток открытия
ALIVE_CHECK_S = 1.0  # жив ли процесс захвата - не чаще (у сторожа это соединение и запрос)
STATE_SAVE_S = 0.5  # state.json - не чаще, кроме смены самой ранней неотданной фразы


# голос из справочника: близость отпечатка фразы к человеку. На созвонах (13 записей,
# эталон по содержанию, отпечаток человека из другой записи) фразы 1-4 с: 17% фраз
# человека не проходят, проходят 4-9% фраз других людей
VOICE_THRESHOLD = 0.45


def voice_ok(voice_print, emb):
    """Фраза (отпечаток emb, None - не считали) голосом человека voice_print; без voice_print - любая."""
    if voice_print is None:
        return True
    return emb is not None and float(voice_print @ emb) >= VOICE_THRESHOLD


def capture_command(kind, spec, host, path, flags=()):
    """Команда процесса захвата: помощник пишет источник в журнал path; нет устройства - SystemExit.

    raw среди flags - микрофон Windows без обработки драйвера (в других системах ничего не меняет).
    """
    from ..system import audio, native, remote

    rate, output = journal.CAPTURE_RATE, kind == "out"
    if host:
        return native.capture_command(path, f"{host}: выход" if output else host,
                                      remote.source_args(host, output, rate))
    device = audio.loopback(spec) if output else audio.microphone(spec)
    return native.capture_command(path, device.name, native.source_args(device, rate, "raw" in flags))


class Capture:
    """Процесс захвата: закрытый stdin - сигнал закончить."""

    def __init__(self, kind, spec, host, path, flags=()):
        window = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
        self.proc = subprocess.Popen(capture_command(kind, spec, host, path, flags), stdin=subprocess.PIPE,
                                     stdout=subprocess.DEVNULL, **window)

    def alive(self):
        return self.proc.poll() is None

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(5)
        except (OSError, subprocess.TimeoutExpired):
            from ..system import native

            native.kill_hosted(self.proc)  # в macOS под host - ещё процесс с микрофоном (#137)


class SupervisedCapture:
    """Процесс захвата у сторожа: переживает падение рабочего процесса."""

    def __init__(self, kind, spec, host, path, flags=(), adopt=False):
        """flags - флаги микрофона (ключ источника): сторож отдаёт их подхватившему рабочему."""
        from ..client import supervisor

        self.sv, self.path = supervisor, str(path)
        if not adopt:
            supervisor.call({"cmd": "capture", "kind": kind, "spec": spec, "host": host, "path": self.path,
                             "flags": list(flags),
                             "command": capture_command(kind, spec, host, self.path, flags)})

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
    from ..client import supervisor

    return SupervisedCapture if supervisor.address() else Capture


DEBUG = bool(__import__("os").environ.get("BORMO_DEBUG"))


def debug(*args):
    if DEBUG:
        print("# hub:", *args, file=sys.stderr, flush=True)


RECENT = 300  # столько последних фраз источника помнить: переподключившемуся клиенту
RECENT_AUDIO_S = 120  # и столько секунд - звук фраз без отпечатка голоса: вернувшемуся клиенту с voice
SILENT_MIC_S = 3.0  # микрофон с начала отдаёт столько ровных нулей - сказать клиентам
ADOPT_GRACE_S = 60  # подхваченный захват без подписчиков столько ждёт переподключения


def silent_mic_note(name):
    """Микрофон отдаёт ровные нули: живой микрофон даже в тишине шумит."""
    if sys.platform == "darwin":
        return (f"внимание: микрофон {name} отдаёт ровную тишину - похоже, у приложения \"Бормотограф\" нет "
                f"разрешения на микрофон (\"Системные настройки\" > \"Конфиденциальность и безопасность\" > "
                f"\"Микрофон\"); после обновления помощника bormotograf macOS спрашивает его заново")
    return f"внимание: микрофон {name} отдаёт ровную тишину - похоже, он выключен в системе или к нему нет доступа"


def mic_first(specs):
    """Источники в порядке открытия: микрофоны раньше выхода.

    В macOS микрофон блютуз-наушников не отдаёт звука, если process tap на их
    выходе уже открыт; открытый раньше микрофон tap не мешает (#244).
    """
    return sorted(specs, key=lambda spec: spec[0] != "mic")


class Source:
    """Один источник: процесс захвата, его журнал и разбор журнала на фразы."""

    def __init__(self, hub, key, path=None):
        """key - (вид, устройство, машина, флаги микрофона)."""
        self.hub, self.key, self.kind = hub, key, key[0]
        self.flags = key[3]
        adopted = path is not None
        # подхваченный после перезапуска рабочего процесса: клиенты ещё переподключаются за пропущенным
        self.adopted = adopted
        self.path = journal.root() / f"{self.kind}-{uuid.uuid4().hex[:8]}" if path is None else journal.Path(path)
        self.reader = journal.Reader(self.path)  # имя устройства, ошибки и сообщения захвата
        self.position = self._saved_position() if adopted else 0  # до этого сэмпла журнал разобран
        if adopted:
            self.capture = SupervisedCapture(*key[:3], self.path, self.flags, adopt=True)
        else:
            self.capture = None  # запустит wait_ready: не под блокировкой hub, в которой создан источник
        self.recent = collections.deque(maxlen=RECENT)
        self.inflight = {}  # фраза отрезана, но ещё не отдана: номер -> её первый сэмпл журнала
        self.inflight_lock = threading.Lock()
        self.serial = 0
        self.safe = self.position  # с этого сэмпла начать новому рабочему: ничего не потеряется
        self.save_lock = threading.Lock()
        self.saved = (None, None, 0.0)  # записанные позиция, самая ранняя неотданная фраза, время записи
        self.stop = threading.Event()
        self.changed = threading.Event()  # подписки сменились: сказать разбору сразу, а не через CONTROL_S
        # устройство открыто (или не открылось - failed): до этого имя и путь журнала не окончательные,
        # повтор открытия (#82) меняет путь; вторая подписка ждёт этого (#134)
        self.ready = threading.Event()
        self.failed = None
        self.name = None
        self.note = None  # предупреждение о микрофоне: и тем, кто подпишется позже
        self.volume = None  # --mic-gain system: подстройка громкости входа (micvolume.SystemVolume)
        self.ear = None  # разбор журнала (ear.Ear), пока источник слушается
        self.ear_lock = threading.Lock()  # новый разбор узнаёт сыгранное агентом до того, как спросят ещё
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _saved_position(self):
        try:
            return int(json.loads((self.path / "state.json").read_text(encoding="utf-8"))["position"])
        except (OSError, ValueError, KeyError):
            return 0

    def wait_ready(self):
        """Имя устройства, когда захват начался; ошибка устройства - SystemExit.

        Не начал писать за START_TIMEOUT_S - один раз заново: на холодном старте процесс захвата
        бывает медленнее (импорт с диска, антивирус), а CoreAudio и WASAPI изредка зависают на
        открытии устройства. Второй процесс стартует с прогретого диска.
        """
        self._start_capture()
        if self._wait_started(START_TIMEOUT_S):
            return self.name
        print(f"# {self.kind}: устройство не открылось за {START_TIMEOUT_S} с, запускаю захват заново",
              file=sys.stderr, flush=True)
        self.capture.close()
        models.remove_tree(self.path)
        self.path = journal.root() / f"{self.kind}-{uuid.uuid4().hex[:8]}"
        self.reader = journal.Reader(self.path)
        self._start_capture()
        if self._wait_started(2 * START_TIMEOUT_S):
            return self.name
        raise SystemExit(f"устройство {self.kind} не открылось за {START_TIMEOUT_S} + {2 * START_TIMEOUT_S} с")

    def _start_capture(self):
        """Выбрать устройство и запустить захват: перечень устройств и помощник по ssh - это секунды."""
        self.capture = self.hub.start_capture(*self.key[:3], self.path, self.flags)
        if self.stop.is_set():  # hub закрыли, пока устройство выбиралось: close захвата ещё не видел
            self.capture.close()
            raise SystemExit("фоновый процесс остановлен")

    def close_capture(self):
        if self.capture:
            self.capture.close()

    def _wait_started(self, timeout):
        """True - захват начался (self.name известно), False - не успел; ошибка устройства - SystemExit."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            error = self.reader.error()
            if error:
                raise SystemExit(error)
            if self.reader.started():
                self.name = self.reader.info().get("name") or self.kind
                return True
            if not self.capture.alive():
                raise SystemExit(self.reader.error() or "процесс захвата звука завершился")
            time.sleep(POLL_S)
        return False

    def _run(self):
        try:
            self._listen()
        except (Exception, SystemExit) as e:  # noqa: BLE001 - не умирать молча: клиенты ждали бы фраз вечно
            import traceback

            traceback.print_exc()
            self.hub.source_failed(self, f"ошибка обработки звука {self.kind}: {type(e).__name__}: {e}")

    @property
    def gain(self):
        """Цифровое усиление тихого микрофона (по умолчанию; флаг nogain - без него)."""
        return self.kind == "mic" and "nogain" not in self.flags

    def _listen(self):
        """Пока источник нужен: держать разбор и следить за захватом."""
        if self.kind == "mic" and "sysgain" in self.flags and self.volume is None:
            from ..voice import micvolume

            self.volume = micvolume.SystemVolume(self.key[1], self.key[2],
                                                 note=lambda text: self.hub.source_note(self, text))
        wanted = self._wanted()
        ear = self._start_ear(wanted)
        next_alive_check = 0.0
        while ear:
            self.changed.wait(CONTROL_S)
            self.changed.clear()
            if self.stop.is_set():
                return
            for note in self.reader.notes():
                self.hub.source_note(self, note)
            if ear.exit_code() is not None:
                ear = self._restart_ear(ear, wanted)
                continue
            if wanted != (wanted := self._wanted()):
                ear.state(*wanted)
            error = self.reader.error()
            if not error and time.monotonic() >= next_alive_check:
                next_alive_check = time.monotonic() + ALIVE_CHECK_S
                error = None if self.capture.alive() else "процесс захвата звука завершился"
            if error:
                ear.finish()
                self.hub.source_failed(self, self.reader.error() or error)
                return

    def _wanted(self):
        """Что нужно от разбора: (журнал выхода той же машины, замечать перебивание, фразы не нужны)."""
        # только запись (raw): ей нужен журнал, а не фразы - подавитель и нарезчик не гонять
        idle = not self.adopted and self.hub.records_only(self.key)
        if self.kind != "mic":
            return None, False, idle
        out = self.hub.paired_out(self)
        # путь журнала, а не источник: повтор открытия выхода (#82) меняет его, читать надо новый (#134)
        return out and out.path, self.hub.interrupting(self.key), idle

    def _start_ear(self, wanted):
        """Запустить разбор с первого неотданного сэмпла; None - источник уже закрывают."""
        is_mic = self.kind == "mic"
        with self.ear_lock:
            if self.stop.is_set():
                return None
            self.ear = Ear(self.path, self._heard, self.safe, self.gain, "typing" in self.flags,
                           SILENT_MIC_S if is_mic else 0)
            self.ear.state(*wanted)
            for start, samples in self.hub.said.recent(self.key[2]) if is_mic else ():
                self.ear.said(start, samples)
            self.ear.listen()
            return self.ear

    def _restart_ear(self, ear, wanted):
        """Разбор упал: продолжить с места, на котором он остановился."""
        code = ear.exit_code()
        ear.close()
        if time.monotonic() - ear.started < EAR_RETRY_S:
            raise SystemExit(f"разбор звука завершился (код {code})")
        print(f"# {self.kind}: разбор звука завершился (код {code}), запускаю заново", file=sys.stderr, flush=True)
        return self._start_ear(wanted)

    def agent_said(self, start, samples):
        """Агент на машине этого микрофона начал играть samples: разбору - образец его голоса."""
        with self.ear_lock:
            if self.ear:
                self.ear.said(start, samples)

    def agent_cut(self, t):
        """Ответ агента оборван в момент t."""
        with self.ear_lock:
            if self.ear:
                self.ear.cut(t)

    def _heard(self, kind, value, samples):
        """Событие разбора."""
        if kind == "position":
            self.position, self.safe = value["read"], value["safe"]
            self.save_state()
        elif kind == "speech":
            self.hub.speech(self.key, value)
        elif kind == "phrase":
            self._phrase(value, samples)
        elif kind == "barge":
            debug(f"mic: пользователь перебил агента, t={value:.2f}")
            self.hub.interrupt(self.key[2], value)
        elif kind == "silent":
            from ..voice import playback

            if not playback.mic_muted():  # выключили мы сами на время подсказки (say --mute-mic)
                self.hub.source_note(self, silent_mic_note(self.name or self.kind))

    def _phrase(self, phrase, samples):
        """Фраза отрезана: в очередь на распознавание, эхо - отбросить."""
        volume = self.volume  # другой поток может уже возвращать громкость (release_volume)
        if volume:
            volume.observe(phrase["level"], phrase["peak"])
        with self.inflight_lock:
            self.serial += 1
            serial = self.serial
            if not phrase["echo"]:
                self.inflight[serial] = phrase["first"]
        debug(f"{self.kind}: фраза {serial} отрезана, {phrase}")
        if not phrase["echo"]:
            self.hub.phrases.put((self, phrase["started"], samples, phrase["subtracted"], serial))

    def done(self, serial):
        """Фраза отдана (или отброшена): позиция для нового рабочего может уйти дальше."""
        with self.inflight_lock:
            self.inflight.pop(serial, None)
        self.save_state()

    def save_state(self):
        """Позиция, с которой новый рабочий процесс начнёт без потерь: до самой ранней неотданной фразы.

        Пишется не чаще STATE_SAVE_S, но сразу, когда сменилась самая ранняя неотданная фраза:
        иначе новый рабочий повторил бы уже отданную. Между записями позиция отстаёт
        не больше чем на STATE_SAVE_S без речи - перечитать её не страшно.
        """
        with self.save_lock:
            with self.inflight_lock:
                earliest = min(self.inflight.values(), default=None)
                position = max(min([self.safe, *self.inflight.values()]), 0)
            saved_position, saved_earliest, saved_at = self.saved
            now = time.monotonic()
            if position == saved_position or (earliest == saved_earliest and now - saved_at < STATE_SAVE_S):
                return
            try:
                models.write_json(self.path / "state.json", {"position": position})
                self.saved = (position, earliest, now)
            except OSError:
                pass

    def release_volume(self):
        """--mic-gain system: вернуть прежнюю громкость входа."""
        volume, self.volume = self.volume, None
        if volume:
            volume.close()

    def close_ear(self):
        """Разбор больше не нужен; источник к этому времени остановлен (stop) или отказал."""
        with self.ear_lock:
            ear, self.ear = self.ear, None
        if ear:
            ear.close()

    def close(self):
        self.stop.set()
        self.changed.set()
        self.close_capture()
        if self.thread.is_alive():
            self.thread.join(2)
        self.close_ear()
        self.release_volume()
        models.remove_tree(self.path)  # звук разговора не храним


class Hub:
    """Подписки на источники звука и рассылка распознанных фраз.

    recognize(samples, asr) -> текст; is_playback(start, end, host) -> фраза пришлась
    на воспроизведение say; start_capture(kind, spec, host, path, flags) -> объект с
    alive() и close().
    """

    def __init__(self, recognize, is_playback, start_capture=None, adopt=(), embed=None, on_interrupt=None):
        """adopt - захваты, которые уже идут у сторожа (после перезапуска рабочего процесса);
        embed(samples) -> нормированный отпечаток голоса фразы (для подписки с voice);
        on_interrupt(host) - пользователь перебил агента на машине host: замолчать."""
        self.recognize, self.is_playback = recognize, is_playback
        self.embed, self.on_interrupt = embed, on_interrupt
        self.interrupters = {}  # id подписки -> ключ источника: обрывать ответ агента
        self.voices = {}  # id подписки -> (имя, отпечаток человека из справочника)
        self.speech_subs = {}  # ключ источника -> {id подписки: send}: начало и конец речи
        self.start_capture = start_capture or default_capture()
        self.lock = threading.Lock()
        self.embed_lock = threading.Lock()  # отпечатки считают поток фраз и подписка
        self.sources = {}  # ключ -> Source
        self.subscribers = {}  # ключ -> {id подписки: (send, asr)}
        self.orphans = {}  # ключ -> до какого времени ждать подписчиков
        self.raw = {}  # id подписки записи -> send: ей только сказать, что процесс остановлен
        self.phrases = queue.Queue()
        self.said = echo.Said()
        self.ids = 0
        threading.Thread(target=self._worker, daemon=True).start()
        for desc in adopt:
            key = (desc["kind"], desc.get("spec"), desc.get("host"), tuple(desc.get("flags") or ()))
            source = Source(self, key, desc["path"])
            debug(f"{key[0]}: подхвачен с сэмпла {source.position}")
            source.name = source.reader.info().get("name") or key[0]
            source.ready.set()
            self.sources[key] = source
            self.orphans[key] = time.time() + ADOPT_GRACE_S
        # когда известны все: накопленный микрофон разбирается с первого сэмпла, и ему нужен звук выхода
        for source in list(self.sources.values()):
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

    def subscribe(self, specs, send, asr=None, since=None, raw=False, mic_flags=(), interrupt=False, voice=None,
                  speech=False):
        """specs: [(kind, spec, host)]; send(dict) - в соединение клиента; since - время
        последней полученной фразы: переподключившемуся клиенту прислать пропущенные.

        raw - нужен только звук (запись звонка): фразы такому подписчику не
        распознаются и не шлются, источник просто держится открытым.
        mic_flags - "raw" (микрофон Windows без обработки драйвера), "typing" (стук
        клавиш не продлевает фразу), "nogain" (без усиления тихого микрофона),
        "sysgain" (и подстраивать громкость входа в системе); interrupt - обрывать
        ответ агента, когда пользователь заговорил; voice - только фразы голосом этого человека из справочника;
        speech - присылать и {"speech": true|false}: в источнике началась или кончилась речь.

        Возвращает id подписки, имена устройств и пути журналов; ошибка устройства - SystemExit.
        """
        voice_print = self._voice_print(voice) if voice else None
        with self.lock:
            self.ids += 1
            sid = self.ids
            if voice_print is not None:
                self.voices[sid] = (voice, voice_print)
        names, paths = {}, {}
        opening = []  # источник, устройство которого открывает эта подписка
        try:
            for kind, spec, host in mic_first(specs):
                key = (kind, spec, host, tuple(sorted(mic_flags)) if kind == "mic" else ())
                source, fresh, missed, note = self._register(sid, key, send, asr, raw, speech, since, interrupt)
                self._subscriptions_changed()
                self._open(source, fresh, opening)
                names[kind] = source.name or kind
                paths[kind] = str(source.path)
                if since is not None and not raw:  # своей модели (asr) - текст модели по умолчанию: лучше, чем потерять
                    self._send_missed(kind, since, missed, voice_print, send)
                if note:
                    send({"note": note})
        except BaseException as e:
            self.unsubscribe(sid)
            if opening:
                # устройство не открылось, а к источнику успел подписаться другой клиент:
                # ему - ошибка, иначе он ждал бы фраз от источника, который никто не читает
                self.source_failed(opening[0], str(e) or type(e).__name__)
            raise
        return sid, names, paths

    def _register(self, sid, key, send, asr, raw, speech, since, interrupt):
        """Подписать sid на источник key (создать, если его нет): (источник, новый, пропущенное, замечание)."""
        with self.lock:
            if interrupt and key[0] == "mic":
                self.interrupters[sid] = key
            source = self.sources.get(key)
            fresh = source is None
            if fresh:
                source = Source(self, key)
                self.sources[key] = source
            self.subscribers.setdefault(key, {})[sid] = (None if raw else send, asr)
            if raw:
                self.raw[sid] = send
            elif speech:
                self.speech_subs.setdefault(key, {})[sid] = send
            # [событие, отпечаток, звук]: отпечаток недостающим посчитаем при досылке, вне блокировки
            missed = [entry for entry in source.recent if since is not None and entry[0]["t"] > since]
            return source, fresh, missed, None if raw else source.note

    @staticmethod
    def _open(source, fresh, opening):
        """Новый источник - открыть устройство (opening - на случай отказа); чужой - дождаться, пока откроют."""
        if fresh:
            opening.append(source)
            source.wait_ready()
            source.ready.set()
            source.thread.start()
            opening.clear()
            return
        # источник открывает другая подписка: имя и путь журнала - когда откроет (#134)
        if not source.ready.wait(READY_WAIT_S):
            raise SystemExit(f"устройство {source.kind} не открылось за {READY_WAIT_S} с")
        if source.failed:
            raise SystemExit(source.failed)

    def _send_missed(self, kind, since, missed, voice_print, send):
        """Переподключившемуся клиенту - фразы после since (с voice - только его голосом)."""
        debug(f"{kind}: подписка since={since:.2f}, пропущено {len(missed)}")
        for entry in missed:
            if voice_print is not None and entry[1] is None and entry[2] is not None and self.embed:
                # фраза распознана, пока клиента с voice не было (перезапуск рабочего процесса)
                with self.embed_lock:
                    entry[1] = self.embed(entry[2])
            if voice_ok(voice_print, entry[1]):
                send(entry[0])

    def _voice_print(self, name):
        """Отпечаток человека из справочника; нет такого - SystemExit."""
        from ..voice import speakers

        reference = speakers.load_reference()
        found = [n for n in reference if n.lower() == name.lower()]
        if not found:
            raise SystemExit(f"в справочнике голосов нет '{name}': bormo voices - список, "
                             f"как добавить себя - bormo name")
        if self.embed is None:
            raise SystemExit("фоновый процесс не умеет сравнивать голоса: обновите bormo")
        v = np.mean(reference[found[0]], axis=0)
        return v / (np.linalg.norm(v) or 1)

    def interrupting(self, key):
        """Кто-то из подписчиков источника просит обрывать ответ агента."""
        with self.lock:
            return key in self.interrupters.values()

    def interrupts_on(self, host):
        """Кто-то слушает микрофон машины host с interrupt: ответ агента там нужно уметь оборвать."""
        with self.lock:
            return any(key[2] == host for key in self.interrupters.values())

    def interrupt(self, host, t):
        """Пользователь перебил агента на машине host в момент t.

        Есть кому замолчать (on_interrupt) - образец обрежет stopped() по фактической остановке:
        звук смолкает позже обнаружения, и его хвост иначе остался бы в микрофоне невычтенным.
        """
        if self.on_interrupt:
            self.on_interrupt(host)
        else:
            self._cut(host, t)

    def _cut(self, host, t):
        """Ответ на машине host оборван в момент t: и для слов ответа, и для разбора её микрофонов."""
        self.said.cut(host, t)
        for source in self._mics(host):
            source.agent_cut(t)

    def _subscriptions_changed(self):
        """Источники - пересчитать, что им нужно от разбора."""
        with self.lock:
            sources = list(self.sources.values())
        for source in sources:
            source.changed.set()

    def _mics(self, host):
        """Источники - микрофоны машины host."""
        with self.lock:
            return [source for source in self.sources.values() if source.kind == "mic" and source.key[2] == host]

    def stopped(self, host, t=None):
        """Оборванный ответ агента смолк: образец и текст - только до этого момента.

        t - когда play() вернулся; звук ещё звучит из буфера устройства, по ssh - и помощника
        на той машине, пока до него дойдёт обрыв.
        """
        from ..system import audio, remote

        t = time.time() if t is None else t
        self._cut(host, t + (remote.STOP_S if host else audio.PLAY_BUFFER_S))

    def unsubscribe(self, sid):
        closing = []
        with self.lock:
            self.raw.pop(sid, None)
            self.interrupters.pop(sid, None)
            self.voices.pop(sid, None)
            for subs in self.speech_subs.values():
                subs.pop(sid, None)
            for key in list(self.subscribers):
                self.subscribers[key].pop(sid, None)
                if not self.subscribers[key]:
                    del self.subscribers[key]
                    source = self.sources.pop(key, None)
                    if source:
                        closing.append(source)
        self._subscriptions_changed()
        for source in closing:  # устройство закрывается: больше никто не слушает
            source.close()

    def listening(self):
        with self.lock:
            return bool(self.subscribers)

    def records_only(self, key):
        """Все подписчики источника - запись (raw): фразы никому не нужны."""
        with self.lock:
            subs = self.subscribers.get(key, {})
            return bool(subs) and all(send is None for send, _ in subs.values())

    def speech(self, key, active):
        """В источнике key началась (active) или кончилась речь - подписчикам с speech."""
        with self.lock:
            targets = list(self.speech_subs.get(key, {}).values())
        for send in targets:
            send({"speech": active})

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
        source.failed = error
        source.ready.set()  # ждущие подписки - с ошибкой, а не до срока
        with self.lock:
            targets = list(self.subscribers.get(source.key, {}).values())
            if self.sources.get(source.key) is source:
                del self.sources[source.key]
        for send, _ in targets:
            if send:
                send({"error": error})
        source.close_capture()
        source.close_ear()
        source.release_volume()
        models.remove_tree(source.path)

    def source_note(self, source, note):
        """Предупреждение об источнике: клиенты печатают его, фразы идут дальше."""
        print(f"# {note}", file=sys.stderr, flush=True)
        with self.lock:
            source.note = note
            targets = list(self.subscribers.get(source.key, {}).values())
        for send, _ in targets:
            if send:
                send({"note": note})

    def played(self, samples, rate, host=None, start=None, text=""):
        """Агент начинает играть samples (на машине host): образец для микрофона той машины."""
        start, samples = time.time() if start is None else start, echo.to_rate(samples, rate)
        self.said.add(host, start, samples, text)
        for source in self._mics(host):
            source.agent_said(start, samples)

    def paired_out(self, mic):
        """Источник выхода той же машины, что микрофон (для подавителя эха): с любыми флагами микрофона."""
        with self.lock:
            for source in self.sources.values():
                if source.kind == "out" and source.key[2] == mic.key[2]:
                    return source
        return None

    def _phrase_print(self, source, samples):
        """Отпечаток голоса фразы, если его ждёт подписчик с voice."""
        with self.lock:
            wanted = any(sid in self.voices for sid in self.subscribers.get(source.key, {}))
        if not (wanted and self.embed):
            return None
        with self.embed_lock:
            return self.embed(samples)

    def _worker(self):
        while True:
            source, started, samples, subtracted, serial = self.phrases.get()
            try:
                self._handle(source, started, samples, subtracted, serial)
            # одна фраза не должна остановить остальные; SystemExit - ошибка модели ("нет модели
            # распознавания"): непойманный, он молча завершил бы этот поток, и фразы пропали бы у всех
            except (Exception, SystemExit) as e:  # noqa: BLE001
                print(f"# фраза {source.kind}: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            finally:
                source.done(serial)

    def _handle(self, source, started, samples, subtracted, serial):
        """Одна отрезанная фраза: отсеять голос агента, распознать, запомнить и разослать подписчикам."""
        end = started + len(samples) / stt.RATE
        # для перебивания голос агента вычтен, и фразу, где только его остаток, разбор уже отбросил:
        # по времени ответа выбрасывалась бы и та, которой пользователь его перебил (#131). Без
        # перебивания - по времени ответа: эхо из динамиков ноутбука подавитель срезает на
        # 2-5 дБ, и его обрывки проходили речью (#181)
        if not subtracted and self.is_playback(started, end, source.key[2]):  # ответ на машине источника (#136)
            return
        if self._raw_only(source):
            return
        texts = {None: self.recognize(samples, None)}  # и для памяти недавних фраз
        if source.kind == "mic" and texts[None] and echo.repeats(texts[None], self.said.text(source.key[2], started, end)):
            debug(f"mic: фраза {serial} - слова агента, отброшена: {texts[None]}")
            return
        emb = self._phrase_print(source, samples) if texts[None] else None
        targets = self._remember(source, started, texts[None], emb, samples)
        self._deliver(source, started, samples, serial, targets, texts, emb)

    def _raw_only(self, source):
        """Источник слушает только запись: распознавать некому."""
        with self.lock:
            subs = self.subscribers.get(source.key, {})
            return bool(subs) and not any(send for send, _ in subs.values())

    def _remember(self, source, started, text, emb, samples):
        """Запомнить фразу для переподключившихся и вернуть, кому её слать: [(sid, (send, asr))].

        Подписчики - после распознавания (оно бывает долгим) и вместе с записью в память:
        переподключившийся клиент получит фразу ровно один раз.
        """
        with self.lock:
            targets = [(sid, t) for sid, t in self.subscribers.get(source.key, {}).items() if t[0]]
            if text:
                # без отпечатка - со звуком: клиенту с voice, который вернётся позже, отпечаток
                # посчитается при досылке; звук старше RECENT_AUDIO_S не хранится
                keep = samples if emb is None and self.embed and source.kind == "mic" else None
                source.recent.append([{"t": started, "who": source.kind, "text": text}, emb, keep])
                for entry in source.recent:
                    if entry[0]["t"] >= started - RECENT_AUDIO_S:
                        break
                    entry[2] = None
        return targets

    def _deliver(self, source, started, samples, serial, targets, texts, emb):
        """Разослать фразу: каждому - в его модели распознавания и, с voice, только его голосом."""
        with self.lock:
            voices = {sid: self.voices.get(sid) for sid, _ in targets}
        for sid, (send, asr) in targets:
            if voices[sid] and not voice_ok(voices[sid][1], emb):
                debug(f"{source.kind}: фраза {serial} - не голос {voices[sid][0]}, не отдана")
                continue
            if asr not in texts:
                texts[asr] = self.recognize(samples, asr)
            if texts[asr]:
                send({"t": started, "who": source.kind, "text": texts[asr]})
        debug(f"{source.kind}: фраза {serial} отдана {len(targets)} подписчикам: {texts}")
