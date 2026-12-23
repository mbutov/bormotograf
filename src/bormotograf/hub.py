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

Голос агента: фоновый процесс сам играет ответы `say` и помнит их сэмплы
(Said). Если выход не слушается (`chat`), микрофон очищается от них тем же
подавителем, и пользователь, перебивший агента, остаётся слышен.

Отсев, до распознавания:

* микрофон, очищенный от голоса агента, - фраза намного тише этого голоса
  (AEC_RESIDUAL_DB): его остаток;
* без такой очистки - фраза, больше чем наполовину пришедшаяся на
  воспроизведение `say`, - голос агента (из динамиков в микрофон и на выход);
* фраза очищенного микрофона тише звука выхода больше чем на
  AEC_RESIDUAL_DB - остаток эха (на записи с роликом в динамиках остатки
  были на 28-32 дБ тише выхода, речь пользователя - на 11-19 дБ);
* без подавителя - фраза микрофона, чья громкость повторяет звук выхода с
  задержкой до ECHO_LAG_S (правило расшифровки записи по дорожкам).

После распознавания: фраза микрофона во время ответа, почти целиком из слов
этого ответа, - его начало, которое подавитель не успел вычесть.

По просьбе подписчика (`chat`):

* interrupt - пользователь заговорил, пока агент отвечает, - ответ
  обрывается (Hub.on_interrupt): подавителю не приходится разделять двойную
  речь, при которой он глушит и пользователя (BargeIn);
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
import re
import subprocess
import sys
import threading
import time
import uuid

import numpy as np

from . import aec, journal, stt

POLL_S = 0.03
START_TIMEOUT_S = 10  # устройство не открылось за это время - захват заново, ждать вдвое дольше, потом ошибка
READY_WAIT_S = 50  # вторая подписка ждёт, пока первая откроет устройство: дольше двух попыток открытия
ALIVE_CHECK_S = 1.0  # жив ли процесс захвата - не чаще (у сторожа это соединение и запрос)
STATE_SAVE_S = 0.5  # state.json - не чаще, кроме смены самой ранней неотданной фразы
AEC_HOLD_S = 0.3  # микрофон обрабатывается с этой задержкой: журнал выхода должен успеть дописаться
AEC_WAIT_S = 1.5  # выход не писал дольше - не ждать его
AEC_RESIDUAL_DB = -22.0
AEC_REMOVED_DB = 10.0  # подавитель срезал больше - в окне остался только голос агента
RESIDUAL_WINDOW_S = 0.5
RESYNC_S = 0.03  # образец опоздал относительно часов микрофона больше - сдвинуть
RESYNC_EARLY_S = 0.15  # опережение образца терпеть до этого: подавитель его вычитает, а сдвиг сбивает
QUIET_DB = -50.0  # выход тише - собеседник молчит, сравнивать не с чем


def level_db(samples):
    return 10 * np.log10(np.mean(np.asarray(samples, dtype=np.float64) ** 2) + 1e-12)


BARGE_FRAMES = 15  # перебивание: 0.45 с микрофона после подавителя
BARGE_SPEECH = 0.7  # из них речь - не меньше такой доли кадров
BARGE_GRACE_S = 1.0  # первую секунду ответа подавитель ещё не сошёлся: эхо проходит почти целиком
ECHO_WINDOW = 5  # образец голоса агента к кадру микрофона - за столько кадров: эхо приходит позже и с отзвуком
ECHO_FIT = 300  # остаток эха (микрофон после подавителя минус образец) - медиана по стольким кадрам, 9 с ответа
ECHO_MIN_FIT = 30  # меньше кадров - остаток эха ещё не известен
ECHO_MARGIN_DB = 6.0  # речь пользователя поверх ответа - громче ожидаемого остатка эха на столько
# голос из справочника: близость отпечатка фразы к человеку. На созвонах (13 записей,
# эталон по содержанию, отпечаток человека из другой записи) фразы 1-4 с: 17% фраз
# человека не проходят, проходят 4-9% фраз других людей
VOICE_THRESHOLD = 0.45
SAID_KEEP_S = 120  # сыгранное агентом помнить столько: образец для вычитания из микрофона
SAID_TAIL_S = 0.5  # звук агента доходит до микрофона с задержкой
REPEAT_SHARE = 0.6  # столько слов фразы микрофона из текста агента - это его голос
SIMILAR_WORD = 0.8  # искажённое эхо: слово агента с другим окончанием (difflib, "готова" - "готово" 0.83)
SIMILAR_MIN_LEN = 4  # короткие слова ("да", "нет", "так") - только точно
SAID_TEXT_MARGIN_S = 1.0  # слова ответа "около фразы": темп речи по ответу неровный, с запасом


def to_rate(samples, rate):
    """Звук say в частоту распознавания: фильтр и линейная интерполяция (образцу для AEC хватает)."""
    samples = np.asarray(samples, dtype=np.float32)
    if rate == stt.RATE:
        return samples
    if rate > stt.RATE:  # против наложения: всё выше новой половины частоты убрать
        taps = 63
        cutoff = 0.45 * stt.RATE / rate
        n = np.arange(taps) - (taps - 1) / 2
        h = 2 * cutoff * np.sinc(2 * cutoff * n) * np.hamming(taps)
        samples = np.convolve(samples, (h / h.sum()).astype(np.float32), mode="same")
    t = np.arange(int(len(samples) * stt.RATE / rate)) * rate / stt.RATE
    return np.interp(t, np.arange(len(samples)), samples).astype(np.float32)


class Said:
    """Что сыграл агент (say) и когда, по машинам: образец голоса агента для подавителя эха.

    Голос агента из динамиков попадает в микрофон. Его сэмплы известны точно,
    поэтому микрофон очищается от них так же, как от звука собеседника, и
    пользователь, перебивший агента, остаётся слышен.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.items = {}  # машина (None - эта) -> [(начало по часам, звук 16 кГц, текст)]

    def add(self, host, start, samples, text=""):
        with self.lock:
            items = self.items.setdefault(host, [])
            items.append((start, samples, text or ""))
            self._prune(items)

    def _prune(self, items):
        old = time.time() - SAID_KEEP_S
        while items and items[0][0] + len(items[0][1]) / stt.RATE < old:
            del items[0]

    def active(self, host):
        with self.lock:
            items = self.items.get(host)
            if items:
                self._prune(items)
            return bool(items)

    def audio(self, host, t0, n):
        """Голос агента с момента t0, n сэмплов; тишина там, где он молчал."""
        out = np.zeros(n, dtype=np.float32)
        with self.lock:
            items = list(self.items.get(host, ()))
        for start, samples, _ in items:
            a = int(round((start - t0) * stt.RATE))
            lo, hi = max(a, 0), min(a + len(samples), n)
            if lo < hi:
                out[lo:hi] += samples[lo - a:hi - a]
        return out

    def playing(self, host, t):
        """Начало ответа, который звучит в момент t, или None."""
        with self.lock:
            for start, samples, _ in self.items.get(host, ()):
                if start <= t < start + len(samples) / stt.RATE:
                    return start
        return None

    def cut(self, host, t):
        """Ответ оборван в момент t: дальше его нет ни в образце, ни в тексте."""
        with self.lock:
            items = self.items.get(host, [])
            for k, (start, samples, text) in enumerate(items):
                if start <= t < start + len(samples) / stt.RATE:
                    keep = max(int((t - start) * stt.RATE), 0)
                    # текст - в той же доле, что и звук: темп (букв в секунду) остаётся прежним
                    items[k] = (start, samples[:keep], text[:len(text) * keep // max(len(samples), 1)])

    def text(self, host, start, end):
        """Что говорил агент, пока звучала фраза [start, end]: ответы, на которые она хотя бы
        наполовину пришлась (с запасом на задержку звука).

        Суфлёр: пользователь повторяет подсказку собеседнику сразу после неё. Такая фраза
        лишь краем задевает ответ и не должна считаться его эхом.

        Из ответа - только слова, звучавшие около фразы (по равномерному темпу, с запасом
        SAID_TEXT_MARGIN_S), а не весь текст: эхо состоит только из них, а короткая реплика
        пользователя поверх длинного ответа ("Нет, не так") почти вся есть где-то в ответе.
        """
        with self.lock:
            items = list(self.items.get(host, ()))
        need = (end - start) / 2
        parts = []
        for t, samples, text in items:
            length = len(samples) / stt.RATE
            if min(end, t + length + SAID_TAIL_S) - max(start, t) < need or not length:
                continue
            per_s = len(text) / length  # букв в секунду
            a = int(max(start - t - SAID_TAIL_S - SAID_TEXT_MARGIN_S, 0) * per_s)
            b = int(min(end - t + SAID_TEXT_MARGIN_S, length) * per_s)
            while a > 0 and text[a - 1].isalnum():  # слово целиком
                a -= 1
            while b < len(text) and text[b].isalnum():
                b += 1
            parts.append(text[a:b])
        return " ".join(parts)


def voice_ok(voice_print, emb):
    """Фраза (отпечаток emb, None - не считали) голосом человека voice_print; без voice_print - любая."""
    if voice_print is None:
        return True
    return emb is not None and float(voice_print @ emb) >= VOICE_THRESHOLD


def _same_word(word, known):
    """Слово агента и в искажённом эхе: распознаватель меняет окончания ("готова" вместо "готово").

    Короче SIMILAR_MIN_LEN букв - только точно; длиннее - похожесть не меньше SIMILAR_WORD
    (не "сделай" и "сделать": пользователь отвечает словами агента)."""
    if word in known:
        return True
    if len(word) < SIMILAR_MIN_LEN:
        return False
    from difflib import SequenceMatcher

    return any(len(other) >= SIMILAR_MIN_LEN and SequenceMatcher(None, word, other).ratio() >= SIMILAR_WORD
               for other in known)


def repeats(phrase, said):
    """Фраза почти целиком из слов агента: его голос, прошедший мимо подавителя."""
    words = [w.replace("ё", "е") for w in re.findall(r"\w+", phrase.lower())]
    known = {w.replace("ё", "е") for w in re.findall(r"\w+", said.lower())}
    if not words or not known:
        return False
    return sum(_same_word(w, known) for w in words) >= REPEAT_SHARE * len(words)


class BargeIn:
    """Пользователь заговорил поверх ответа агента: микрофон после подавителя.

    Перебил - если за BARGE_FRAMES кадров речь занимает BARGE_SPEECH кадров и
    ответ звучит дольше BARGE_GRACE_S.

    Пока остаток эха не известен (первые ECHO_MIN_FIT кадров), речь - ещё и
    если подавитель срезал меньше AEC_REMOVED_DB: голос агента он срезает на
    10-15 дБ от сырого микрофона, речь пользователя - на 1-5 дБ. Когда остаток
    известен, это сравнение не нужно и мешает: в комнате с отзвуком AEC3 при
    двойной речи срезает и пользователя на 9-13 дБ, а при громком динамике - на
    15-20 дБ, и перебить не удавалось (#118).

    Речь - кадр выше порога нарезчика и громче ожидаемого остатка эха на
    ECHO_MARGIN_DB. Остаток эха - насколько микрофон после подавителя тише
    образца голоса агента (медиана за ECHO_FIT кадров ответа, с первой его
    секунды). Где подавитель не сходится (Mac mini, гарнитура на столе слышит
    динамики громко, #92), эхо срезано на 0-5 дБ, выше порога нарезчика, и без
    этой проверки ответ обрывался собственным голосом.
    """

    def __init__(self):
        self.frames = collections.deque(maxlen=BARGE_FRAMES)
        self.refs = collections.deque(maxlen=ECHO_WINDOW)  # мощность образца последних кадров
        self.residual = collections.deque(maxlen=ECHO_FIT)  # после подавителя минус образец, дБ

    def learn(self, after, ref):
        """Кадр после подавителя и образец к нему, пока звучит ответ (и в первую секунду):
        запомнить остаток эха. Возвращает (уровень после подавителя, ожидаемое эхо или None)."""
        self.refs.append(np.mean(ref.astype(np.float64) ** 2))
        ref_db = 10 * np.log10(max(self.refs) + 1e-12)
        after_db = level_db(after)
        if ref_db > QUIET_DB:  # агент звучит: в микрофоне его эхо (и, может быть, пользователь)
            self.residual.append(after_db - ref_db)
        if len(self.residual) < ECHO_MIN_FIT or ref_db <= QUIET_DB:
            return after_db, None
        return after_db, ref_db + float(np.median(self.residual))

    def push(self, raw, after, threshold, ref=None):
        """Кадр до и после подавителя (и образец голоса агента к нему); True - пользователь говорит."""
        after_db, echo_db = self.learn(after, ref) if ref is not None else (level_db(after), None)
        speech = after_db > threshold and (echo_db is None or after_db > echo_db + ECHO_MARGIN_DB)
        self.frames.append((speech, np.mean(raw.astype(np.float64) ** 2),
                            np.mean(after.astype(np.float64) ** 2), echo_db is not None))
        if len(self.frames) < BARGE_FRAMES or sum(f[0] for f in self.frames) < BARGE_SPEECH * BARGE_FRAMES:
            return False
        if all(f[3] for f in self.frames):  # остаток эха известен во всём окне: речь уже громче его
            return True
        before = 10 * np.log10(sum(f[1] for f in self.frames) + 1e-12)
        kept = 10 * np.log10(sum(f[2] for f in self.frames) + 1e-12)
        return kept - before > -AEC_REMOVED_DB

    def reset(self):
        self.frames.clear()


class Capture:
    """Процесс захвата: закрытый stdin - сигнал закончить."""

    def __init__(self, kind, spec, host, path, flags=()):
        cmd = [sys.executable, "-m", "bormotograf.capture", kind, str(path)]
        if spec:
            cmd += ["--spec", spec]
        if host:
            cmd += ["--ssh", host]
        if "raw" in flags:
            cmd += ["--raw"]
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

    def __init__(self, kind, spec, host, path, flags=(), adopt=False):
        """flags - флаги микрофона (ключ источника): сторож отдаёт их подхватившему рабочему."""
        from . import supervisor

        self.sv, self.path = supervisor, str(path)
        if not adopt:
            supervisor.call({"cmd": "capture", "kind": kind, "spec": spec, "host": host, "path": self.path,
                             "flags": list(flags)})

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


class Source:
    """Один источник: процесс захвата, чтение его журнала, нарезка на фразы."""

    def __init__(self, hub, key, path=None):
        """key - (вид, устройство, машина, флаги микрофона)."""
        self.hub, self.key, self.kind = hub, key, key[0]
        self.flags = key[3]
        adopted = path is not None
        # подхваченный после перезапуска рабочего процесса: клиенты ещё переподключаются за пропущенным
        self.adopted = adopted
        self.path = journal.root() / f"{self.kind}-{uuid.uuid4().hex[:8]}" if path is None else journal.Path(path)
        self.reader = journal.Reader(self.path, self._saved_position() if adopted else 0, stt.RATE)
        if adopted:
            self.reader.clock_offset = 0
            self.capture = SupervisedCapture(*key[:3], self.path, self.flags, adopt=True)
        else:
            self.capture = hub.start_capture(*key[:3], self.path, self.flags)
        self.recent = collections.deque(maxlen=RECENT)
        self.inflight = {}  # фраза отрезана, но ещё не отдана: номер -> её первый сэмпл журнала
        self.inflight_lock = threading.Lock()
        self.serial = 0
        self.safe = self.reader.position  # с этого сэмпла начать новому рабочему: ничего не потеряется
        self.save_lock = threading.Lock()
        self.saved = (None, None, 0.0)  # записанные позиция, самая ранняя неотданная фраза, время записи
        self.stop = threading.Event()
        # устройство открыто (или не открылось - failed): до этого имя и путь журнала не окончательные,
        # повтор открытия (#82) меняет путь; вторая подписка ждёт этого (#134)
        self.ready = threading.Event()
        self.failed = None
        self.name = None
        self.note = None  # предупреждение о микрофоне: и тем, кто подпишется позже
        self.heard = self.kind != "mic"  # для микрофона: был ли хоть один не нулевой сэмпл
        self.volume = None  # --mic-gain system: подстройка громкости входа (micvolume.SystemVolume)
        self.seg = None
        self.silent = 0  # ровных нулей с начала, сэмплов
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
        if self._wait_started(START_TIMEOUT_S):
            return self.name
        print(f"# {self.kind}: устройство не открылось за {START_TIMEOUT_S} с, запускаю захват заново",
              file=sys.stderr, flush=True)
        self.capture.close()
        from . import models

        models.remove_tree(self.path)
        self.path = journal.root() / f"{self.kind}-{uuid.uuid4().hex[:8]}"
        self.reader = journal.Reader(self.path, 0, stt.RATE)
        self.safe = 0
        self.capture = self.hub.start_capture(*self.key[:3], self.path, self.flags)
        if self._wait_started(2 * START_TIMEOUT_S):
            return self.name
        raise SystemExit(f"устройство {self.kind} не открылось за {START_TIMEOUT_S} + {2 * START_TIMEOUT_S} с")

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
            self._read_loop()
        except (Exception, SystemExit) as e:  # noqa: BLE001 - не умирать молча: клиенты ждали бы фраз вечно
            import traceback

            traceback.print_exc()
            self.hub.source_failed(self, f"ошибка обработки звука {self.kind}: {type(e).__name__}: {e}")

    def _segmenter(self):
        self.seg = stt.Segmenter(self._phrase, clock=lambda: self.reader.time_of(self.reader.position),
                                 typing="typing" in self.flags,
                                 on_speech=lambda active: self.hub.speech(self.key, active), gain=self.gain)
        return self.seg

    @property
    def gain(self):
        """Цифровое усиление тихого микрофона (по умолчанию; флаг nogain - без него)."""
        return self.kind == "mic" and "nogain" not in self.flags

    def _read_loop(self):
        if self.kind == "mic" and "sysgain" in self.flags and self.volume is None:
            from . import micvolume

            self.volume = micvolume.SystemVolume(self.key[1], self.key[2],
                                                 note=lambda text: self.hub.source_note(self, text))
        state = _ReadState(self._segmenter())
        while not self.stop.is_set():
            data = self.reader.read()
            if len(data) == 0:
                if self._capture_failed(state):
                    return
                time.sleep(POLL_S)
                continue
            if not self.heard:
                self._check_silence(data)
            if self._records_only(state):
                continue
            if state.idle:  # появился подписчик на фразы: нарезка с этого места, подавитель - заново
                state.wake(self._segmenter())
            state.buf = np.concatenate([state.buf, data])
            self._process(state)
        state.seg.flush()

    def _capture_failed(self, state):
        """Звука нет: захват сообщил об ошибке или его процесс умер (проверка - раз в ALIVE_CHECK_S)."""
        error = self.reader.error()
        dead = False
        if not error and time.monotonic() >= state.next_alive_check:
            state.next_alive_check = time.monotonic() + ALIVE_CHECK_S
            dead = not self.capture.alive()
        if error or dead:
            self.hub.source_failed(self, error or "процесс захвата звука завершился")
            return True
        return False

    def _records_only(self, state):
        """Только запись (raw): ей нужен журнал, а не фразы - подавитель и нарезчик не гонять."""
        if self.adopted or not self.hub.records_only(self.key):
            return False
        if not state.idle:
            state.seg.flush()
            state.idle, state.buf = True, np.zeros(0, dtype=np.float32)
        self.safe = self.reader.position
        self.save_state()
        return True

    def _choose_reference(self, state):
        """Образец для вычитания: звук выхода той же машины, а если выход не слушается -
        голос агента, сыгранный недавно (say); сменился - подавитель заново."""
        out = self.hub.paired_out(self) if self.kind == "mic" else None
        said = self.kind == "mic" and out is None and self.hub.said.active(self.key[2])
        # путь журнала - тоже: повтор открытия выхода (#82) меняет его, читать надо новый (#134)
        reference = ("out", out, out.path) if out else ("said", None, None) if said else None
        if reference != state.paired:  # выход начали или перестали слушать, агент заговорил
            state.paired = reference
            state.canceller = self.hub.echo_canceller() if reference and self.hub.echo_canceller else None
            self.ref = journal.Reader(out.path, rate=stt.RATE) if state.canceller and out else None
            self.ref_t = self.ref_index = None
        self.aec = reference[0] if state.canceller else None

    def _process(self, state):
        """Целые кадры накопленного звука: вычесть образец и отдать нарезчику."""
        self._choose_reference(state)
        # журнал выхода должен успеть дописаться; голос агента известен заранее
        usable = self._out_ready(len(state.buf)) if self.aec == "out" else len(state.buf)
        whole = max(usable, 0) // stt.FRAME * stt.FRAME
        if whole == 0:
            return
        factor = self.reader.factor  # данные прочитаны - частота журнала известна
        start = self.reader.position - len(state.buf) * factor  # сэмпл журнала у buf[0]
        chunk, ref = state.buf[:whole], None
        if state.canceller:
            ref = self._reference(start, whole)
            chunk = state.canceller.process(chunk, ref)
        self._push(state, start, chunk, ref)
        state.buf = state.buf[whole:]
        # ещё не отрезанная фраза (кадры у нарезчика) и необработанный хвост - тоже не отданы
        self.safe = self.reader.position - (len(state.buf) + len(state.seg.frames) * stt.FRAME) * factor
        self.save_state()

    def _push(self, state, start, chunk, ref):
        """Кадры - нарезчику со временем по журналу; пока звучит ответ - следить за перебиванием."""
        factor, whole = self.reader.factor, len(chunk)
        # образец - голос агента или звук выхода (live, record слушают выход той же машины):
        # голос агента играет на выходе и есть в обоих; без "out" перебивание молча не работало (#131)
        watch = self.aec in ("said", "out") and self.hub.interrupting(self.key)
        # остаток эха перебивание оценивает по голосу агента: в журнале выхода его может и не
        # быть (say играет на другом устройстве), и тогда эхо принималось за речь пользователя
        if watch:
            barge_ref = ref if self.aec == "said" else \
                self.hub.said.audio(self.key[2], self.reader.time_of(start), whole)
        for i in range(0, whole, stt.FRAME):
            end_index = start + (i + stt.FRAME) * factor
            state.seg.clock = lambda idx=end_index: self.reader.time_of(idx)
            self.frame_end = end_index
            state.seg.push(chunk[i:i + stt.FRAME])
            if watch:
                self._watch_barge_in(state.barge, state.buf[i:i + stt.FRAME], chunk[i:i + stt.FRAME], state.seg,
                                     end_index, barge_ref[i:i + stt.FRAME])

    def _watch_barge_in(self, barge, raw, after, seg, index, ref):
        """Пользователь заговорил, пока звучит ответ агента: оборвать ответ."""
        t = self.reader.time_of(index)
        started = self.hub.said.playing(self.key[2], t)
        if started is None:
            barge.reset()
            return
        if t - started < BARGE_GRACE_S:  # первая секунда: перебивать нельзя, но остаток эха - запомнить
            barge.learn(after, ref)
            barge.reset()
            return
        if barge.push(raw, after, seg.threshold(), ref):
            barge.reset()
            debug(f"mic: пользователь перебил агента, t={t:.2f}")
            self.hub.interrupt(self.key[2], t)

    def _check_silence(self, data):
        """Микрофон с начала отдаёт ровные нули: выключен или нет доступа (macOS - без разрешения)."""
        if data.any():
            self.heard = True
            return
        self.silent += len(data)
        if self.silent < SILENT_MIC_S * stt.RATE:
            return
        self.heard = True  # сказать один раз
        from . import mute

        if not mute.active():  # выключили мы сами на время подсказки (say --mute-mic)
            self.hub.source_note(self, silent_mic_note(self.name or self.kind))

    def _out_ready(self, n):
        """Сколько из n последних прочитанных сэмплов микрофона отдать подавителю эха по выходу.

        Не ближе AEC_HOLD_S к концу и только то, для чего выход уже записан:
        отставший захват выхода (перегрузка, ssh) дал бы подавителю тишину вместо образца,
        и эхо ушло бы фразой. Последний звук выхода старше AEC_WAIT_S - не ждать его:
        остановившийся захват выхода не держит микрофон. Отставание меряется по часам,
        а не по накопленному куску микрофона: поток микрофона, который сам отстал,
        читает сразу до секунды звука, и такой кусок не значит, что выход стоит.
        """
        usable = n - int(AEC_HOLD_S * stt.RATE)
        if n == 0 or not self.ref or not self.ref._rate():
            return usable
        written_t = self.ref.time_of(self.ref.written())
        if written_t < time.time() - AEC_WAIT_S:
            return usable
        factor = self.reader.factor
        first = self.reader.position - n * factor  # сэмпл журнала микрофона у buf[0]
        return min(usable, (self.reader.index_of(written_t) - first) // factor)

    def _reference(self, start, whole):
        """Образец для подавителя к куску микрофона с сэмпла start: звук выхода или голос агента.

        Образец идёт сплошной лентой: кусок за куском без пропусков и повторов,
        иначе подавитель каждый раз заново ищет задержку и пропускает эхо. С
        часами микрофона он сверяется, но сдвигается, только если опоздал больше
        RESYNC_S или опередил больше RESYNC_EARLY_S. Опережение не страшно:
        подавитель вычитает эхо, пришедшее позже образца. А отметки часов журнала
        ставятся при записи и на загруженной машине опаздывают на десятки мс:
        пока их мало (первые секунды), оценка времени скачет, и сдвиг в обе
        стороны на каждый скачок сбивал подавитель как раз на эхе.
        """
        now = self.reader.time_of(start)
        if self.ref_t is None or self._drifted(self.ref_t - now):
            self.ref_t, self.ref_index = now, None
        t0 = self.ref_t
        self.ref_t += whole / stt.RATE
        if not self.ref:
            return self.hub.said.audio(self.key[2], t0, whole)
        if not self.ref._rate():  # захват выхода ещё не начал писать
            return np.zeros(whole, dtype=np.float32)
        expected = self.ref.index_of(t0)
        factor = self.ref.factor
        if self.ref_index is None or self._drifted((self.ref_index - expected) / self.ref.native):
            self.ref_index = expected
        ref = self.ref.samples(self.ref_index, whole)
        self.ref_index += whole * factor
        return ref

    @staticmethod
    def _drifted(lead):
        """Образец опережает нужное место на lead с (меньше нуля - опаздывает) настолько, что его сдвинуть."""
        return lead < -RESYNC_S or lead > RESYNC_EARLY_S

    def _phrase(self, started, samples):
        # первый сэмпл фразы - по её времени: длинную фразу нарезчик режет раньше текущего кадра
        first = self.reader.index_of(started)
        with self.inflight_lock:
            self.serial += 1
            serial = self.serial
            self.inflight[serial] = first
        debug(f"{self.kind}: фраза {serial} отрезана, сэмплы {first}..{getattr(self, 'frame_end', '?')}, t={started:.2f}")
        if self.volume:  # уровень речи фразы нарезчик только что запомнил
            from . import micvolume

            micvolume.follow(self.volume, self.seg, samples)
        self.hub.phrases.put((self, started, samples, getattr(self, "aec", False), serial))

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
                journal.write_json(self.path / "state.json", {"position": position})
                self.saved = (position, earliest, now)
            except OSError:
                pass

    def release_volume(self):
        """--mic-gain system: вернуть прежнюю громкость входа."""
        volume, self.volume = self.volume, None
        if volume:
            volume.close()

    def close(self):
        self.stop.set()
        self.capture.close()
        if self.thread.is_alive():
            self.thread.join(2)
        self.release_volume()
        from . import models

        models.remove_tree(self.path)  # звук разговора не храним


class _ReadState:
    """Состояние чтения источника между кусками журнала: нарезчик, хвост звука, подавитель."""

    def __init__(self, seg):
        self.seg = seg
        self.buf = np.zeros(0, dtype=np.float32)  # в частоте stt.RATE
        self.canceller = self.paired = None
        self.barge = BargeIn()
        self.next_alive_check = 0.0
        self.idle = False  # только запись: фразы никому не нужны

    def wake(self, seg):
        """Снова нужны фразы: нарезка с этого места, подавитель - заново."""
        self.idle, self.seg, self.canceller, self.paired = False, seg, None, None


class Hub:
    """Подписки на источники звука и рассылка распознанных фраз.

    recognize(samples, asr) -> текст; is_playback(start, end, host) -> фраза пришлась
    на воспроизведение say; start_capture(kind, spec, host, path, flags) -> объект с
    alive() и close().
    """

    def __init__(self, recognize, is_playback, start_capture=None, echo_canceller="default", adopt=(),
                 embed=None, on_interrupt=None):
        """adopt - захваты, которые уже идут у сторожа (после перезапуска рабочего процесса);
        embed(samples) -> нормированный отпечаток голоса фразы (для подписки с voice);
        on_interrupt(host) - пользователь перебил агента на машине host: замолчать."""
        self.recognize, self.is_playback = recognize, is_playback
        self.embed, self.on_interrupt = embed, on_interrupt
        self.interrupters = {}  # id подписки -> ключ источника: обрывать ответ агента
        self.voices = {}  # id подписки -> (имя, отпечаток человека из справочника)
        self.speech_subs = {}  # ключ источника -> {id подписки: send}: начало и конец речи
        self.start_capture = start_capture or default_capture()
        self.echo_canceller = aec.default_canceller() if echo_canceller == "default" else echo_canceller
        self.lock = threading.Lock()
        self.embed_lock = threading.Lock()  # отпечатки считают поток фраз и подписка
        self.sources = {}  # ключ -> Source
        self.subscribers = {}  # ключ -> {id подписки: (send, asr)}
        self.orphans = {}  # ключ -> до какого времени ждать подписчиков
        self.raw = {}  # id подписки записи -> send: ей только сказать, что процесс остановлен
        self.phrases = queue.Queue()
        self.said = Said()
        self.ids = 0
        threading.Thread(target=self._worker, daemon=True).start()
        for desc in adopt:
            key = (desc["kind"], desc.get("spec"), desc.get("host"), tuple(desc.get("flags") or ()))
            source = Source(self, key, desc["path"])
            debug(f"{key[0]}: подхвачен с сэмпла {source.reader.position}")
            source.name = source.reader.info().get("name") or key[0]
            source.ready.set()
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
            for kind, spec, host in specs:
                key = (kind, spec, host, tuple(sorted(mic_flags)) if kind == "mic" else ())
                source, fresh, missed, note = self._register(sid, key, send, asr, raw, speech, since, interrupt)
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
        from . import speakers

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
            self.said.cut(host, t)

    def stopped(self, host, t=None):
        """Оборванный ответ агента смолк: образец и текст - только до этого момента.

        t - когда play() вернулся; звук ещё звучит из буфера устройства, по ssh - и помощника
        на той машине, пока до него дойдёт обрыв.
        """
        from . import audio, remote

        t = time.time() if t is None else t
        self.said.cut(host, t + (remote.STOP_S if host else audio.PLAY_BUFFER_S))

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
        source.capture.close()
        source.release_volume()
        from . import models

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
        self.said.add(host, time.time() if start is None else start, to_rate(samples, rate), text)

    def _agent_voice(self, source, started, samples):
        """Фраза микрофона, очищенного от голоса агента, - его остаток, а не речь пользователя."""
        tail = int(SAID_TAIL_S * stt.RATE)  # голос агента доходит до микрофона с задержкой
        reference = self.said.audio(source.key[2], started - SAID_TAIL_S, len(samples) + tail)
        return self._residual(source, started, samples, reference, tail, "голос агента")

    def _residual(self, source, started, samples, reference, tail, what):
        """После подавителя во фразе остался только остаток вычтенного звука (reference - образец
        с SAID_TAIL_S до начала фразы, tail сэмплов запаса на задержку).

        Остаток - если в каждом окне RESIDUAL_WINDOW_S, где что-то слышно, фраза и намного тише
        образца (AEC_RESIDUAL_DB), и намного тише сырого микрофона: подавитель срезал больше
        AEC_REMOVED_DB. Одного сравнения с образцом мало: это цифровой звук, а на тихом
        микрофоне (массив микрофонов ноутбука) живой пользователь тоже тише его на 20 дБ и
        больше. По окнам - потому что остаток эха и пользователь бывают одной фразой.
        """
        n = len(samples)
        raw = journal.Reader(source.path, rate=stt.RATE).audio(started, started + n / stt.RATE)
        step = int(RESIDUAL_WINDOW_S * stt.RATE)
        verdicts = []
        for i in range(0, n - step // 5, step):
            after = level_db(samples[i:i + step])
            if after <= QUIET_DB:
                continue
            ref_db = level_db(reference[i:i + step + tail])
            before = level_db(raw[i:i + step]) if len(raw) > i else after
            verdicts.append(ref_db > QUIET_DB and after - ref_db < AEC_RESIDUAL_DB
                            and after - before < -AEC_REMOVED_DB)
            debug(f"mic: фраза {started:.2f} +{i / stt.RATE:.1f} с: после подавителя {after:.1f} дБ,"
                  f" до {before:.1f} дБ, {what} {ref_db:.1f} дБ - {'остаток' if verdicts[-1] else 'речь'}")
        if not verdicts:
            # ни одного слышного окна: остаток (вычтено всё), только если образец в это время звучал;
            # иначе это тихая речь при молчащем агенте и выходе - её выбрасывать нельзя
            return level_db(reference) > QUIET_DB
        return all(verdicts)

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

    def _echo_of_out(self, source, started, samples, aec):
        """Фраза микрофона - эхо собеседника из динамиков."""
        from .transcribe import ECHO_ENVELOPE, echo_similarity

        out = self.paired_out(source)
        if out is None:
            return False
        end = started + len(samples) / stt.RATE
        reader = journal.Reader(out.path, rate=stt.RATE)  # своё чтение: у потока выхода своя позиция
        if aec == "out":  # микрофон уже очищен: остаток эха - намного тише выхода
            reference = reader.audio(started - SAID_TAIL_S, end)
            return self._residual(source, started, samples, reference, int(SAID_TAIL_S * stt.RATE), "выход")
        return echo_similarity(samples, reader.audio(started, end)) > ECHO_ENVELOPE

    def _worker(self):
        while True:
            source, started, samples, aec, serial = self.phrases.get()
            try:
                self._handle(source, started, samples, aec, serial)
            # одна фраза не должна остановить остальные; SystemExit - ошибка модели ("нет модели
            # распознавания"): непойманный, он молча завершил бы этот поток, и фразы пропали бы у всех
            except (Exception, SystemExit) as e:  # noqa: BLE001
                print(f"# фраза {source.kind}: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            finally:
                source.done(serial)

    def _handle(self, source, started, samples, aec, serial):
        """Одна отрезанная фраза: отсеять эхо, распознать, запомнить и разослать подписчикам."""
        if self._is_echo(source, started, samples, aec) or self._raw_only(source):
            return
        # проверки эха выше - по сырому звуку, распознавание и отпечаток - по поднятому
        samples = stt.normalize(samples) if source.gain else samples
        texts = {None: self.recognize(samples, None)}  # и для памяти недавних фраз
        end = started + len(samples) / stt.RATE
        if source.kind == "mic" and texts[None] and repeats(texts[None], self.said.text(source.key[2], started, end)):
            debug(f"mic: фраза {serial} - слова агента, отброшена: {texts[None]}")
            return
        emb = self._phrase_print(source, samples) if texts[None] else None
        targets = self._remember(source, started, texts[None], emb, samples)
        self._deliver(source, started, samples, serial, targets, texts, emb)

    def _is_echo(self, source, started, samples, aec):
        """Фраза - ответ агента или звук выхода, услышанный микрофоном."""
        end = started + len(samples) / stt.RATE
        # с перебиванием голос агента вычтен: отбросить только его остаток, иначе фраза,
        # которой пользователь перебил ответ, выбрасывалась бы вся вместе со временем
        # воспроизведения (#131). Без перебивания - по времени ответа: эхо из динамиков
        # ноутбука подавитель срезает на 2-5 дБ, и его обрывки проходили речью (#181)
        if self.interrupting(source.key) and (aec == "said" or (aec == "out" and source.kind == "mic")):
            if self._agent_voice(source, started, samples):
                return True
        elif self.is_playback(started, end, source.key[2]):  # ответ на машине источника (#136)
            return True
        return source.kind == "mic" and self._echo_of_out(source, started, samples, aec)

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


def open_device(kind, spec=None, host=None, raw=False):
    """Настоящие устройства (в процессе захвата): имя и функция stop -> кадры.

    raw - микрофон Windows без обработки драйвера (в других системах ничего не меняет).
    """
    import os

    rate, block = journal.CAPTURE_RATE, journal.CAPTURE_RATE * stt.FRAME // stt.RATE
    if os.environ.get("BORMO_TEST_AUDIO"):  # проверка связки целиком: устройства из файлов
        from . import testing

        return testing.open_device(kind, rate, block)
    from . import audio

    if host:
        name = host if kind == "mic" else f"{host}: выход"
        from . import remote

        return name, lambda stop: remote.frames(host, stop, output=kind == "out", rate=rate, block=block)
    device = audio.microphone(spec) if kind == "mic" else audio.loopback(spec)
    return device.name, lambda stop: audio.frames(device, stop, rate=rate, block=block, raw=raw and kind == "mic")
