"""Распознавание файлов: `bormo transcribe ФАЙЛ...`.

Голосовые (ogg, m4a, mp3), записи встреч (wav, mkv, mp4). Файл читает, режет на
фразы и распознаёт помощник (native/bormotograf/src/voice/recording), здесь -
подписи и вывод: каждая строка - "[ЧЧ:ММ:СС] текст".

С --speakers строки - "[ЧЧ:ММ:СС] Кто: текст" (см. speakers.py), расшифровка
пишется в <запись>.txt (или -o): её потом правит `bormo name`.

Запись `bormo record` с дорожками "микрофон" и "собеседники" распознаётся
по дорожкам, как `bormo live`: всё с микрофона сказал владелец компьютера
(--me), всё с выхода - собеседники (--them, а с --speakers разметка по
голосам только этой дорожки). Фразы с микрофона, повторяющие собеседника в
то же время, - эхо из динамиков, они отбрасываются.
"""

import os
import sys
import time
from pathlib import Path

from . import audiofile, stt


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

    note = stage  # предупреждение: файл оборван

    def part(self, done_s, total_s):
        """Разобрано done_s из total_s секунд записи; total_s 0 - сколько всего, неизвестно."""
        now = time.monotonic()
        if not self.tty or now - self.shown < self.INTERVAL_S:
            return
        self.shown = now
        text = f"#   {stamp(done_s)}"
        if total_s:
            text += f" из {stamp(total_s)} ({min(int(100 * done_s / total_s), 100)}%)"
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

    def note(self, text):
        print(f"# {text}", file=sys.stderr, flush=True)

    def part(self, done_s, total_s):
        pass

    def clear(self):
        pass


QUIET = Quiet()


def in_server(path, me, them, said=()):
    """Короткий файл - в фоновом процессе: фразы или None (делать самому).

    macOS: фоновый процесс работает от имени Бормотограф.app, и чтение файла из "Документов",
    "Рабочего стола", "Загрузок" потребовало бы у приложения ещё одно разрешение (#111). Файл читает
    эта команда: копия во временном каталоге, а длинные файлы фоновый процесс и так не берёт.
    """
    from ..client import server

    asr = os.environ.get("BORMO_ASR")
    if sys.platform != "darwin":
        return server.ask(cmd="transcribe", path=str(path.resolve()), me=me, them=them, asr=asr, said=list(said))
    try:
        seconds = audiofile.duration(path)
    except Exception:  # noqa: BLE001 - не звук: ошибку скажет распознавание здесь
        return None
    if not seconds or seconds > server.MAX_FILE_S:
        return None
    import shutil
    import tempfile

    with tempfile.TemporaryDirectory(prefix="bormo-") as folder:
        copy = Path(folder) / f"audio{path.suffix}"
        shutil.copyfile(path, copy)
        try:
            return server.ask(cmd="transcribe", path=str(copy), me=me, them=them, asr=asr, said=list(said))
        except SystemExit as e:  # в ошибке - имя файла пользователя, а не временной копии
            raise SystemExit(str(e).replace(str(copy), str(path))) from None


def labeled_phrases(path, recognizer, speakers=False, num_speakers=0, key="", me="я", them="собеседник",
                    report=QUIET, said=()):
    """[(начало, кто или None, текст)] для одного файла; не звук и не видео - audiofile.Unreadable.

    said - [(начало, конец)] подсказок агента от начала записи.
    """
    report.stage(f"чтение {Path(path).name}")
    found = recognizer.file(path, report, said)
    if not speakers:
        who = {"mic": me, "out": them}
        return [(start, who.get(track), text) for start, _, text, track in found]
    from .speakers import label

    report.stage("разметка по голосам")
    mine = [(start, me, text) for start, _, text, track in found if track == "mic"]
    others = [(start, end, text) for start, end, text, track in found if track != "mic"]
    labeled = label(others, audiofile.voices(path), key, num_speakers)
    return sorted(mine + labeled, key=lambda p: p[0])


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
            from ..core import models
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
                    try:
                        labeled = labeled_phrases(path, recognizer, speakers, num_speakers, key, me, them, report,
                                                  said)
                    except audiofile.Unreadable as e:  # не звук и не видео, нет звуковой дорожки
                        raise SystemExit(f"{path}: {e}") from None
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
