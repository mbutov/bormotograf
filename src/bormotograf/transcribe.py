"""Распознавание файлов: `bormo transcribe ФАЙЛ...`.

Любой формат, который читает ffmpeg (через PyAV, ставить ffmpeg не надо):
голосовые (ogg, m4a, mp3), записи встреч (wav, mkv, mp4). Длинная запись
режется на фразы детектором речи, каждая строка - "[ЧЧ:ММ:СС] текст".

С --speakers строки - "[ЧЧ:ММ:СС] Кто: текст" (см. speakers.py), расшифровка
пишется в <запись>.txt (или -o): её потом правит `bormo name`.

Запись `bormo record` с дорожками "микрофон" и "собеседники" распознаётся
по дорожкам, как `bormo live`: всё с микрофона сказал владелец компьютера
(--me), всё с выхода - собеседники (--them, а с --speakers разметка по
голосам только этой дорожки). Фразы с микрофона, повторяющие собеседника в
то же время, - эхо из динамиков, они отбрасываются.
"""

import os
import re
import sys
import time
from pathlib import Path

import numpy as np

from . import stt

# дорожки записи `bormo record`
MIC_TRACK = "микрофон"
THEM_TRACK = "собеседники"
MIX_TRACK = "вместе"
ECHO_GAP_S = 1.0  # эхо приходит почти одновременно с оригиналом
ECHO_LAG_S = 0.5  # задержка эха: буфер вывода и путь от динамика до микрофона
AEC_BLOCK = 160  # кадр подавителя эха, 10 мс
AEC_WARM_S = 10.0  # подавитель сначала проходит столько записи вхолостую: узнаёт путь эха (#122)
QUIET_OUT_DB = -50.0  # собеседник тише - вычитать нечего
ECHO_ENVELOPE = 0.6  # огибающие так похожи - эхо, даже если текст распознан иначе
ECHO_ENVELOPE_TEXT = 0.3  # при совпадении слов: "Кирилл, привет" в ответ на "Привет" - не эхо


def _decode(path, index):
    import av  # не при импорте модуля: av загружается долго, а клиенту фонового процесса не нужен

    resampler = av.AudioResampler(format="flt", layout="mono", rate=stt.RATE)
    parts = []
    with av.open(str(path)) as container:
        for frame in container.decode(audio=index):
            for out in resampler.resample(frame):
                parts.append(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):
            parts.append(out.to_ndarray().reshape(-1))
    return np.concatenate(parts).astype(np.float32) if parts else np.zeros(0, dtype=np.float32)


def track_titles(path):
    import av

    with av.open(str(path)) as container:
        return [s.metadata.get("title", "") for s in container.streams.audio]


def load(path):
    """Звук файла: float32, 16 кГц, моно.

    Если звуковых дорожек несколько, берётся общая ("вместе"), а без неё все
    дорожки сводятся в одну.
    """
    titles = track_titles(path)
    if len(titles) <= 1:
        return _decode(path, 0)
    if MIX_TRACK in titles:
        return _decode(path, titles.index(MIX_TRACK))
    tracks = [_decode(path, i) for i in range(len(titles))]
    mixed = np.zeros(max(len(t) for t in tracks), dtype=np.float32)
    for track in tracks:
        mixed[: len(track)] += track
    return np.clip(mixed, -1, 1)


def stamp(seconds):
    """Время от начала файла, всегда ЧЧ:ММ:СС: один формат для разбора агентами и скриптами."""
    seconds = int(seconds)
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def lower_priority():
    """Долгая работа не мешает остальному на машине."""
    if sys.platform == "win32":
        import ctypes

        kernel = ctypes.windll.kernel32
        kernel.SetPriorityClass(kernel.GetCurrentProcess(), 0x4000)  # BELOW_NORMAL
    else:
        os.nice(10)


class Report:
    """Ход расшифровки в stderr, чтобы долгая запись не казалась зависшей.

    Этапы - строками "# этап". При распознавании в терминале под этапом -
    строка "сколько записи разобрано", она обновляется на месте и стирается,
    когда этап кончился. Не в терминале (агент, вывод в файл) - только этапы.
    """

    INTERVAL_S = 0.5  # чаще обновлять строку незачем

    def __init__(self, stream=None):
        self.stream = stream or sys.stderr
        self.tty = self.stream.isatty()
        self.line = ""
        self.shown = 0.0

    def stage(self, text):
        self.clear()
        print(f"# {text}", file=self.stream, flush=True)

    def part(self, done_s, total_s):
        """Разобрано done_s из total_s секунд записи."""
        now = time.monotonic()
        if not self.tty or now - self.shown < self.INTERVAL_S:
            return
        self.shown = now
        percent = int(100 * done_s / total_s) if total_s else 100
        text = f"#   {stamp(done_s)} из {stamp(total_s)} ({percent}%)"
        self.stream.write("\r" + text + " " * max(len(self.line) - len(text), 0))
        self.stream.flush()
        self.line = text

    def clear(self):
        if self.line:
            self.stream.write("\r" + " " * len(self.line) + "\r")
            self.stream.flush()
            self.line = ""


class Quiet:
    """Без хода работы: фоновый процесс разбирает короткие файлы, его вывод - в журнал."""

    def stage(self, text):
        pass

    def part(self, done_s, total_s):
        pass

    def clear(self):
        pass


QUIET = Quiet()


def phrases(samples, recognize, report=QUIET, what="распознавание"):
    """[(начало, конец, текст)] по фразам."""
    total = len(samples) / stt.RATE
    report.stage(f"{what}: {stamp(total)} записи")
    found = []
    for start, segment in stt.split(samples):
        report.part(start, total)
        text = recognize(segment)
        if text:
            found.append((start, start + len(segment) / stt.RATE, text))
    report.clear()
    return found


def _words(text):
    return set(re.findall(r"\w+", text.lower()))


def _envelope(samples, frame=320):
    """Громкость по 20 мс, логарифм."""
    n = len(samples) // frame
    return np.log(np.mean(samples[: n * frame].reshape(n, frame) ** 2, axis=1) + 1e-8)


def echo_similarity(mic, out):
    """Сходство огибающих фразы микрофона и выхода за то же время, 0..1.

    Эхо повторяет громкость выхода с задержкой до ECHO_LAG_S; от уровней
    микрофона и выхода сходство не зависит. Своя речь на фоне собеседника
    и тишина на выходе дают около нуля.
    """
    a, b = _envelope(mic), _envelope(out)
    best = 0.0
    for lag in range(int(ECHO_LAG_S * stt.RATE / 320) + 1):
        x, y = a[lag:], b[: len(b) - lag]
        n = min(len(x), len(y))
        if n < 10 or np.std(x[:n]) < 1e-3 or np.std(y[:n]) < 1e-3:
            continue
        best = max(best, float(np.corrcoef(x[:n], y[:n])[0, 1]))
    return best


def drop_echo(mine, theirs, mic=None, out=None):
    """Убрать фразы микрофона, повторяющие собеседника в то же время.

    Со звуком дорожек (mic, out) эхо - фраза, чья громкость повторяет выход,
    или со словами собеседника и хоть немного похожей громкостью. Без звука -
    только по словам.
    """
    kept = []
    for start, end, text in mine:
        words = _words(text)
        same_words = any(
            s - ECHO_GAP_S < end and start < e + ECHO_GAP_S and len(words & _words(t)) * 2 >= len(words)
            for s, e, t in theirs
        )
        if mic is not None and out is not None:
            a, b = int(start * stt.RATE), int(end * stt.RATE)
            similar = echo_similarity(mic[a:b], out[a:b])
            echo = similar > ECHO_ENVELOPE or (same_words and similar > ECHO_ENVELOPE_TEXT)
        else:
            echo = same_words
        if words and not echo:
            kept.append((start, end, text))
    return kept


def cancel_echo(mic, out):
    """Микрофон без звука собеседников из динамиков: подавитель эха WebRTC AEC3, как в live.

    Дорожки записи bormo record идут по одним часам, звук собеседников - образец
    для вычитания. Без этого речь пользователя, звучавшая поверх эха, пропадала
    вместе с ним: фраза целиком повторяет громкость выхода и отсеивается как эхо.

    Подавитель - всегда, когда собеседник звучит: есть ли эхо, по громкости не
    понять - в гулкой комнате и когда пользователь часто говорит поверх
    собеседника, огибающие эха и наушников почти одинаковы (#122). Сначала он
    проходит начало записи (AEC_WARM_S) вхолостую: пока он не узнал путь эха,
    он глушит и пользователя - в наушниках первые фразы целиком. Без пакета
    livekit или когда собеседник молчит - микрофон как есть.
    """
    from .aec import default_canceller

    canceller = default_canceller()
    if canceller is None or not len(out) or stt.level_db(out) <= QUIET_OUT_DB:
        return mic
    n = -(-len(mic) // AEC_BLOCK) * AEC_BLOCK  # подавитель берёт кадры по 10 мс
    padded = np.pad(mic, (0, n - len(mic)))
    ref = np.zeros(n, dtype=np.float32)
    ref[:min(len(out), n)] = out[:n]
    aec = canceller()
    warm = min(n, int(AEC_WARM_S * stt.RATE) // AEC_BLOCK * AEC_BLOCK)
    aec.process(padded[:warm], ref[:warm])
    return aec.process(padded, ref)[:len(mic)]


def by_tracks(path, titles, recognize, speakers, num_speakers, key, me, them, report=QUIET, said=()):
    """Запись с дорожками микрофона и собеседников: [(начало, кто, текст)].

    said - [(начало, конец)] подсказок агента от начала записи: их голос - на дорожке собеседников
    (там всё, что играет на выходе), такие фразы выбрасываются (#144).
    """
    from .playback import overlaps_playback

    mic = _decode(path, titles.index(MIC_TRACK))
    out = _decode(path, titles.index(THEM_TRACK))
    heard = phrases(out, recognize, report, "распознавание собеседников")
    theirs = [p for p in heard if not overlaps_playback(p[0], p[1], said)]
    report.stage("подавление эха")
    mic = cancel_echo(mic, out)
    # отсев эха - по всему, что звучало, и подсказкам тоже: без наушников микрофон слышит и их
    mine = drop_echo(phrases(mic, recognize, report, "распознавание микрофона"), heard, mic, out)
    if speakers:
        from .speakers import label

        report.stage("разметка по голосам")
        labeled = label(theirs, out, key, num_speakers)
    else:
        labeled = [(start, them, text) for start, _, text in theirs]
    return sorted([(start, me, text) for start, _, text in mine] + labeled, key=lambda p: p[0])


def duration(path):
    """Длительность файла в секундах по заголовку, без декодирования."""
    import av

    with av.open(str(path)) as container:
        return (container.duration or 0) / 1_000_000


def in_server(path, me, them, said=()):
    """Короткий файл - в фоновом процессе: фразы или None (делать самому).

    macOS: фоновый процесс работает от имени Бормотограф.app, и чтение файла из "Документов",
    "Рабочего стола", "Загрузок" потребовало бы у приложения ещё одно разрешение (#111). Файл читает
    эта команда: копия во временном каталоге, а длинные файлы фоновый процесс и так не берёт.
    """
    from . import server

    asr = os.environ.get("BORMO_ASR")
    if sys.platform != "darwin":
        return server.ask(cmd="transcribe", path=str(path.resolve()), me=me, them=them, asr=asr, said=list(said))
    try:
        seconds = duration(path)
    except Exception:  # noqa: BLE001 - не звук: ошибку скажет распознавание здесь
        return None
    if not seconds or seconds > server.MAX_FILE_S:
        return None
    import shutil
    import tempfile

    with tempfile.TemporaryDirectory(prefix="bormo-") as folder:
        copy = Path(folder) / f"audio{path.suffix}"
        shutil.copyfile(path, copy)
        return server.ask(cmd="transcribe", path=str(copy), me=me, them=them, asr=asr, said=list(said))


def labeled_phrases(path, recognize, speakers=False, num_speakers=0, key="", me="я", them="собеседник",
                    report=QUIET, said=()):
    """[(начало, кто или None, текст)] для одного файла."""
    path = Path(path)
    titles = track_titles(path)
    if not titles:  # запись экрана без звука: иначе - IndexError из декодера
        raise SystemExit(f"в файле {path} нет звуковой дорожки")
    report.stage(f"чтение {path.name}")
    if MIC_TRACK in titles and THEM_TRACK in titles:
        return by_tracks(path, titles, recognize, speakers, num_speakers, key, me, them, report, said)
    samples = load(path)
    found = phrases(samples, recognize, report)
    if speakers:
        from .speakers import label

        report.stage("разметка по голосам")
        return label(found, samples, key, num_speakers)
    return [(start, None, text) for start, _, text in found]


def free_path(path):
    """path, а если он занят - path-2, path-3 и т.д. с тем же расширением."""
    candidate, n = path, 1
    while candidate.exists():
        n += 1
        candidate = path.with_name(f"{path.stem}-{n}{path.suffix}")
    return candidate


def transcribe(paths, timestamps=True, speakers=False, num_speakers=0, out=None, me="я", them="собеседник"):
    if out and len(paths) > 1:
        raise SystemExit("-o - только для одного файла")
    recognizer = None
    for path in paths:
        path = Path(path)
        # с --speakers - рядом с записью (так говорят скилл и MCP), а не в текущем каталоге;
        # прежняя расшифровка (может быть, уже с именами) не затирается: следующее свободное имя
        target = Path(out) if out else (free_path(path.with_suffix(".txt")) if speakers else None)
        key = None
        if speakers:
            from . import models
            from .speakers import record_key

            key = record_key(target)
            models.embedding()  # до распознавания: без сети час работы не пропадёт в самом конце (#139)
        # файл назначения - до распознавания: нет каталога или прав - ошибка сразу, а не после (#139)
        created = _claim(target) if target else False
        try:
            # короткие файлы - в фоновом процессе: модель там уже загружена
            # подсказки агента во время bormo record - не реплики собеседника (#144)
            from .playback import said_in

            said = said_in(path)
            labeled = None if speakers else in_server(path, me, them, said)
            if labeled is None:
                report = Report()
                try:
                    if recognizer is None:
                        report.stage("загрузка модели распознавания")
                        lower_priority()
                        recognizer = stt.Recognizer()
                    import av

                    try:
                        labeled = labeled_phrases(path, recognizer, speakers, num_speakers, key, me, them, report,
                                                  said)
                    except av.error.FFmpegError as e:  # не звук и не видео, файл обрезан
                        raise SystemExit(f"не удалось прочитать {path}: {e}") from None
                finally:
                    report.clear()  # строка "разобрано" - не поверх ошибки
        except BaseException:
            if created and target.exists() and target.stat().st_size == 0:  # пустую заготовку не оставлять
                target.unlink()
            raise
        lines = []
        for start, who, text in labeled:
            line = f"{who}: {text}" if who else text
            lines.append(f"[{stamp(start)}] {line}" if timestamps else line)
        # сначала файл, потом stdout: читатель stdout может закрыть его раньше (| head), а
        # распознанное не должно пропасть; не записался файл - текст хотя бы в stdout (#139)
        failed = None
        if target:
            try:
                target.write_text("\n".join(lines) + "\n", encoding="utf-8")
                print(f"# {path.name} -> {target}", file=sys.stderr, flush=True)
            except OSError as e:
                failed = f"не удалось записать {target}: {e}; расшифровка - в выводе выше"
        if len(paths) > 1:
            print(f"== {path}", flush=True)
        for line in lines:
            print(line, flush=True)
        if failed:
            raise SystemExit(failed)


def _claim(target):
    """Создать файл расшифровки заранее; True - его не было. Нельзя записать - SystemExit."""
    existed = target.exists()
    try:
        with open(target, "a", encoding="utf-8"):
            pass
    except OSError as e:
        raise SystemExit(f"не записать расшифровку в {target}: {e}") from None
    return not existed
