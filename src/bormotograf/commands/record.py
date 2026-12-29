"""Запись звонка в файл: `bormo record` (Linux, Windows, macOS).

Первый запуск спрашивает, что и откуда писать, и может сохранить ответы в
~/.config/bormotograf/record.json: дальше запись начинается без вопросов.
`--setup` - спросить заново.

Один файл Matroska, каждое устройство отдельной дорожкой: микрофон, звук
выхода (собеседники), по желанию их смесь, видео всего рабочего стола или
каждого экрана отдельно. Экран пишется в его настоящем разрешении:
уменьшенный не читается.

Пишет системный ffmpeg: экран в Linux - x11grab, в Windows - gdigrab. В
сеансе Wayland экран отдаёт портал рабочего стола, кадры читает GStreamer
(wayland.py). В
macOS 12.3+ ffmpeg не нужен (#113): экран пишет нативный помощник
(ScreenCaptureKit), файл - сам bormo через PyAV (avrecord.py); в более старой
macOS - ffmpeg с avfoundation. Экраны в macOS пишутся по одному: склеить
рабочий стол из нескольких экранов ни тот, ни другой не умеет. Звук ffmpeg
получает от bormo сырым потоком по локальному TCP (в macOS без ffmpeg -
напрямую):

* обычно - из журналов фонового процесса (hub.py): тот же захват, что у
  `bormo live`, одни часы для микрофона и собеседника; захват переживает
  перезапуск рабочего процесса, а пропал журнал - запись переключается на
  своё устройство и заполняет разрыв тишиной;
* без фонового процесса - сама: помощник bormotograf в Windows (ffmpeg не
  умеет записывать звук выхода WASAPI) и в macOS (звук выхода - process
  tap), в Linux - ffmpeg из PulseAudio/PipeWire.

Остановить - q, Ctrl+C, `bormo record --stop` или сигнал TERM (Linux),
файл закрывается правильно.
"""

import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

from ..core import models, programs
from ..system import audio, ffinput, native, wayland
from ..voice import playback
from ..voice.audiofile import MIC_TRACK, MIX_TRACK, THEM_TRACK

AUTO = "auto"
DEFAULTS = {"mic": AUTO, "speaker": AUTO, "mix": True, "video": "none", "screens": [], "fps": 15, "crf": 23}
WINDOWS = sys.platform == "win32"
MACOS = sys.platform == "darwin"
RATE = 48000  # звук в ffmpeg: помощник и журналы захвата (journal.CAPTURE_RATE)
MONITOR = re.compile(r"^\s*\d+: \S+ (\d+)/\d+x(\d+)/\d+\+(\d+)\+(\d+)\s+(\S+)")


def config_path():
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "bormotograf" / "record.json"


def stop_path():
    return config_path().with_name("record.stop")


def pid_path():
    """Идущая запись: номер процесса bormo record и файл записи."""
    return config_path().with_name("record.pid")


STOP_WAIT_S = 15  # --stop ждёт, пока ffmpeg допишет файл
STOP_KILL_S = 20  # ffmpeg не вышел за столько после просьбы остановиться - снять (macOS: ждёт разрешения)


def running():
    """{"pid", "target"} идущей записи или None; отметку умершей записи убрать."""
    path = pid_path()
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
        pid = int(info["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if models.pid_alive(pid):
        from ..system.procs import pid_is_bormo

        if pid_is_bormo(pid):
            return info
    path.unlink(missing_ok=True)  # запись умерла; номер мог достаться чужому процессу (#140)
    return None


def videos_dir():
    """Каталог видео пользователя: в macOS ~/Movies, в Linux - из XDG, иначе ~/Videos."""
    if MACOS:
        return Path.home() / "Movies"
    dirs = Path.home() / ".config" / "user-dirs.dirs"
    if dirs.exists():
        m = re.search(r'^XDG_VIDEOS_DIR="(.+)"', dirs.read_text(encoding="utf-8"), re.M)
        if m:
            return Path(m[1].replace("$HOME", str(Path.home())))
    return Path.home() / "Videos"


def screens():
    """Экраны: [(имя, ширина, высота, x, y)] в настоящих пикселях."""
    if WINDOWS:
        return windows_screens()
    return mac_screens() if MACOS else x11_screens()


def mac_screens():
    """macOS: экраны по CoreGraphics; имя - номер, как у avfoundation ("Capture screen 0" - основной)."""
    import ctypes
    import ctypes.util

    cg = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreGraphics"))

    class Point(ctypes.Structure):
        _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]

    class Size(ctypes.Structure):
        _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]

    class Rect(ctypes.Structure):
        _fields_ = [("origin", Point), ("size", Size)]

    cg.CGGetActiveDisplayList.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32)]
    cg.CGDisplayBounds.restype = Rect
    cg.CGDisplayBounds.argtypes = [ctypes.c_uint32]
    cg.CGDisplayCopyDisplayMode.restype = ctypes.c_void_p
    cg.CGDisplayCopyDisplayMode.argtypes = [ctypes.c_uint32]
    for name in ("CGDisplayModeGetPixelWidth", "CGDisplayModeGetPixelHeight"):
        getattr(cg, name).restype = ctypes.c_size_t
        getattr(cg, name).argtypes = [ctypes.c_void_p]
    cg.CGDisplayModeRelease.argtypes = [ctypes.c_void_p]
    ids = (ctypes.c_uint32 * 16)()
    count = ctypes.c_uint32()
    cg.CGGetActiveDisplayList(16, ids, ctypes.byref(count))
    found = []
    for k in range(count.value):
        bounds = cg.CGDisplayBounds(ids[k])
        mode = cg.CGDisplayCopyDisplayMode(ids[k])
        # в пикселях, а не в точках: на Retina экран пишется вдвое крупнее, чем его размер в точках
        width, height = cg.CGDisplayModeGetPixelWidth(mode), cg.CGDisplayModeGetPixelHeight(mode)
        cg.CGDisplayModeRelease(mode)
        found.append((str(k), width, height, int(bounds.origin.x), int(bounds.origin.y)))
    return found


def windows_screens():
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    try:  # размеры в настоящих пикселях, а не уменьшенные масштабом Windows
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
    except AttributeError:
        pass

    class MonitorInfo(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
            ("szDevice", wintypes.WCHAR * 32),
        ]

    found = []

    def add(monitor, _dc, _rect, _data):
        info = MonitorInfo()
        info.cbSize = ctypes.sizeof(info)
        user32.GetMonitorInfoW(monitor, ctypes.byref(info))
        r = info.rcMonitor
        found.append((info.szDevice.lstrip("\\."), r.right - r.left, r.bottom - r.top, r.left, r.top))
        return True

    callback = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM
    )(add)
    user32.EnumDisplayMonitors(None, None, callback, 0)
    return sorted(found)


def x11_screens():
    out = subprocess.run(["xrandr", "--listmonitors"], capture_output=True, text=True, check=True).stdout
    found = []
    for line in out.splitlines():
        m = MONITOR.match(line)
        if m:
            w, h, x, y = map(int, m.groups()[:4])
            found.append((m[5], w, h, x, y))
    return found


def desktop(found):
    """Весь рабочий стол: (ширина, высота, x, y) рамки вокруг всех экранов."""
    left = min(s[3] for s in found)
    top = min(s[4] for s in found)
    return max(s[3] + s[1] for s in found) - left, max(s[4] + s[2] for s in found) - top, left, top


def can_capture_screen():
    if WINDOWS or MACOS:
        return None
    if wayland.session():
        return wayland.problem()
    if not os.environ.get("DISPLAY"):
        return "нет графического сеанса (DISPLAY)"
    if not programs.which("xrandr"):
        return "нет xrandr: поставьте пакет xorg-xrandr (Arch) или x11-xserver-utils (Debian, Ubuntu)"
    return None


# --- вопросы ---------------------------------------------------------------


def ask(prompt, default=""):
    answer = input(f"{prompt} [{default}]: " if default != "" else f"{prompt}: ").strip()
    return answer or str(default)


def choose(title, options, current=None):
    """options - [(значение, подпись)]; по Enter - current или первый вариант."""
    values = [value for value, _ in options]
    default = values.index(current) + 1 if current in values else 1
    print(f"\n{title}")
    for i, (_, label) in enumerate(options, 1):
        print(f"  {i}) {label}")
    while True:
        answer = ask("номер", default)
        if answer.isdigit() and 1 <= int(answer) <= len(options):
            return options[int(answer) - 1][0]
        print(f"  нужно число от 1 до {len(options)}")


def ask_dir(current):
    """Каталог для записей: Enter - сохранённый или по умолчанию; другой должен уже быть."""
    default = videos_dir()
    while True:
        folder = Path(ask("\nКаталог для записей", current or default)).expanduser().absolute()
        if folder == default or folder.is_dir():  # каталог по умолчанию bormo создаст сам
            return str(folder)
        print(f"  нет каталога {folder}: создайте его или введите другой")
        current = None


YES = {"y", "yes", "д", "да"}
NO = {"n", "no", "т", "нет"}  # т - n в русской раскладке


def yes(prompt, default=True):
    while True:
        answer = ask(f"{prompt} (y/n)", "y" if default else "n").lower()
        if answer in YES:
            return True
        if answer in NO:
            return False
        print("  нужно y или n")


def setup(previous):
    print("Настройка записи. Enter - вариант в скобках.")
    settings = dict(previous)
    found = audio.devices()
    auto_mic = audio.microphone(found=found)
    settings["mic"] = choose(
        "Ваш микрофон:",
        [(AUTO, f"как в bormo: вход гарнитуры (сейчас - {auto_mic.name})")]
        + [(m.id, m.name) for m in found.microphones]
        + [(None, "не записывать")],
        previous["mic"],
    )
    settings["speaker"] = choose(
        "Звук собеседников - то, что играет на выходе:",
        [(AUTO, f"выход по умолчанию (сейчас - {audio.speaker(found=found).name})")]
        + [(s.id, s.name) for s in found.outputs]
        + [(None, "не записывать")],
        previous["speaker"],
    )
    settings["mix"] = bool(settings["mic"] and settings["speaker"]) and yes(
        "\nДобавить общую дорожку (микрофон и собеседники вместе)?", previous["mix"]
    )

    problem = can_capture_screen()
    settings.pop("portal_token", None)  # экраны в Wayland - выбрать заново
    if problem:
        print(f"\nЭкран: {problem}. Пишется только звук.")
        settings["video"] = "none"
    elif not (WINDOWS or MACOS) and wayland.session():
        settings["video"] = choose("Видео:", [
            ("none", "только звук"),
            ("wayland", "экраны, которые выберете в окне системы (Wayland), каждый - отдельной дорожкой"),
        ], previous["video"] if previous["video"] in ("none", "wayland") else "wayland")
        settings["screens"] = []
    else:
        found = screens()
        width, height, _, _ = desktop(found)
        names = ", ".join(f"{n} {w}x{h}" for n, w, h, _, _ in found)
        options = [("none", "только звук")]
        if not MACOS or len(found) == 1:  # avfoundation не склеивает несколько экранов в одну картинку
            options.append(("desktop", f"весь рабочий стол одной картинкой, {width}x{height}"))
        if len(found) > 1:
            options.append(("screens", f"каждый экран отдельной видеодорожкой ({names})"))
        options += [(f"screen:{n}", f"только экран {n} {w}x{h}") for n, w, h, _, _ in found]
        if previous["video"] == "screens" and len(previous["screens"]) == 1:
            current = f"screen:{previous['screens'][0]}"
        else:
            current = previous["video"]
        video = choose("Видео:", options, current)
        if video.startswith("screen:"):
            settings["video"], settings["screens"] = "screens", [video.split(":", 1)[1]]
        elif video == "screens":
            settings["video"], settings["screens"] = "screens", [s[0] for s in found]
        else:
            settings["video"], settings["screens"] = video, []
    if settings["video"] != "none":
        while True:
            answer = ask("\nКадров в секунду (для показа экрана хватает 15)", settings["fps"])
            if answer.isdigit() and 1 <= int(answer) <= 120:
                settings["fps"] = int(answer)
                break
            print("  нужно число от 1 до 120")

    settings["dir"] = ask_dir(settings.get("dir"))
    if not (settings["mic"] or settings["speaker"] or settings["video"] != "none"):
        raise SystemExit("нечего записывать: не выбраны ни звук, ни экран")
    if yes("\nСохранить настройки, чтобы дальше писать без вопросов?", True):
        path = config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"сохранено в {path}, изменить - bormo record --setup")
    return settings


# --- запись ----------------------------------------------------------------


def video_inputs(settings):
    """Экраны для записи: [(подпись, ширина, высота, x, y)] в настоящем разрешении."""
    if settings["video"] in ("none", "wayland"):  # в Wayland экраны даёт портал при записи
        return []
    problem = can_capture_screen()
    if problem:
        raise SystemExit(problem)
    if not (WINDOWS or MACOS) and wayland.session():  # x11grab в Wayland пишет пустоту
        raise SystemExit("сеанс Wayland, а экраны в настройках - для X11: bormo record --setup")
    found = screens()
    if not found:
        raise SystemExit("не найдено ни одного экрана" + (" (дисплей спит?)" if MACOS else "")
                         + ": запишите только звук - bormo record --setup")
    if settings["video"] == "desktop":
        if MACOS:  # одна картинка из нескольких экранов - только основной (avfoundation их не склеивает)
            return [found[0]]
        return [("рабочий стол", *desktop(found))]
    by_name = {s[0]: s for s in found}
    missing = [n for n in settings["screens"] if n not in by_name]
    if missing:
        raise SystemExit(f"нет экранов {', '.join(missing)}, есть {', '.join(by_name)}: bormo record --setup")
    return [by_name[n] for n in settings["screens"]]


def audio_inputs(settings):
    """Звук: [(подпись, устройство, имя)]."""
    found = []
    if settings["mic"]:
        mic = audio.microphone(None if settings["mic"] == AUTO else settings["mic"])
        found.append((MIC_TRACK, mic, mic.name))
    if settings["speaker"]:
        out = audio.loopback(None if settings["speaker"] == AUTO else settings["speaker"])
        found.append((THEM_TRACK, out, out.name))
    return found


def input_queue():
    """-thread_queue_size у входов: в ffmpeg 9.1 эту опцию у входов убрали."""
    try:
        text = subprocess.run([programs.path("ffmpeg"), "-hide_banner", "-h", "full"], capture_output=True, text=True, check=False).stdout
    except OSError:
        return []
    return ["-thread_queue_size", "1024"] if "queued packets from the demuxer" in text else []


def _device_failed(feeder, conn, error):
    """Устройство отказало посреди записи (выдернули гарнитуру): сказать об этом и дальше подавать
    тишину в темпе записи, до остановки - дорожка не обрывается и не расходится с видео (#210)."""
    feeder.error = error
    print(f"# звук {feeder.device.name}: устройство отказало ({error}), дальше в этой дорожке - тишина",
          file=sys.stderr, flush=True)
    chunk = bytes(4 * (RATE // 10))
    due = time.monotonic()
    while not feeder.stop.is_set():
        conn.sendall(chunk)
        due += 0.1
        feeder.stop.wait(max(0.0, due - time.monotonic()))


class Feeder:
    """Windows и macOS: звук устройства (помощник bormotograf) в ffmpeg (ffinput) или в sink -
    avrecord.

    ffmpeg подключается к нему как к входу f32le. Отсчёт звука в ffmpeg
    начинается с первого байта, а устройство открывается позже начала видео,
    поэтому сначала уходит тишина длиной в эту задержку: звук не отстаёт от
    экрана. Тишину на выходе помощник сам заполняет нулями, дорожка
    непрерывна.
    """

    started = None  # время первого подключения ffmpeg - около начала видео
    lock = threading.Lock()

    def __init__(self, device, sink=None):
        self.device, self.sink = device, sink
        self.server = None if sink else ffinput.Listener()
        self.stop = threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def url(self):
        return self.server.url

    def run(self):
        try:
            conn = self.sink or self.server.accept()
            with Feeder.lock:
                Feeder.started = Feeder.started or time.monotonic()
            with conn:
                try:
                    with self.device.recorder(samplerate=RATE) as rec:
                        # задержка - по первому куску, а не по открытию: процесс захвата от имени приложения
                        # (macOS) начинает писать через полсекунды после запуска, и звук ушёл бы на столько
                        # раньше видео
                        first = rec.record(numframes=RATE // 10)[:, 0]
                        lag = time.monotonic() - Feeder.started - len(first) / RATE
                        conn.sendall(bytes(4 * max(int(lag * RATE), 0)))
                        conn.sendall(first.astype("<f4").tobytes())
                        while not self.stop.is_set():
                            conn.sendall(rec.record(numframes=RATE // 10)[:, 0].astype("<f4").tobytes())
                except OSError:
                    raise
                except SystemExit as e:  # помощник вышел: устройство отказало, причина - его
                    _device_failed(self, conn, e)
        except OSError as e:  # ffmpeg закрыл вход
            self.error = e
        finally:
            if self.server:
                self.server.close()

    def close(self):
        self.stop.set()
        self.thread.join(timeout=2)
        if self.server:  # ffmpeg так и не подключился: поток ещё ждёт его
            self.server.close()


class JournalFeeder:
    """Звук из журнала фонового процесса в ffmpeg (ffinput).

    Читает журнал с того сэмпла, что звучал в момент подключения ffmpeg
    (общие часы журналов): микрофон и собеседник не расходятся. Пропал журнал
    (захват остановлен) - переключается на своё устройство, а разрыв
    заполняет тишиной, чтобы звук не отстал от видео.
    """

    def __init__(self, path, device, sink=None):
        self.path, self.device, self.sink = path, device, sink
        self.server = None if sink else ffinput.Listener()
        self.stop = threading.Event()
        self.error = None
        self.switched = False
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def url(self):
        return self.server.url

    def run(self):
        from ..system import journal

        try:
            conn = self.sink or self.server.accept()
            with Feeder.lock:
                Feeder.started = Feeder.started or time.monotonic()
                JournalFeeder.wall = getattr(JournalFeeder, "wall", None) or time.time()
            t0 = JournalFeeder.wall
            reader = journal.Reader(self.path)
            with conn:
                sent = 0  # сэмплов отдано
                for _ in range(100):  # отметка времени появится через доли секунды
                    reader._read_clock()
                    if reader.marks and reader._rate():
                        break
                    time.sleep(0.05)
                if reader.marks and reader._rate():
                    base_i, base_t = min(reader.marks, key=lambda m: abs(m[1] - t0))
                    first = base_i + int(round((t0 - base_t) * reader.native))
                    if first < 0:  # журнал начался позже: тишина до его начала
                        conn.sendall(bytes(4 * -first))
                        sent += -first
                    reader.position = max(first, 0)
                while not self.stop.is_set():
                    for note in reader.notes():
                        print(f"# {note}", file=sys.stderr, flush=True)
                    data = reader._read_native(RATE // 10) if reader._rate() else []
                    if len(data):
                        conn.sendall(data.astype("<f4").tobytes())
                        sent += len(data)
                        continue
                    if not self.path.exists() or reader.ended() or reader.error():
                        self._fallback(conn, t0, sent, reader.error())
                        return
                    time.sleep(0.02)
        except OSError as e:  # ffmpeg закрыл вход
            self.error = e
        finally:
            if self.server:
                self.server.close()

    def _fallback(self, conn, t0, sent, error=None):
        """Журнала больше нет: своё устройство, разрыв - тишиной.

        error - устройство отказало у процесса захвата: открыть его ещё раз (вдруг сбой был разовый),
        не откроется - тишина до конца записи.
        """
        self.switched = True
        why = f"устройство отказало у фонового процесса ({error})" if error else "фоновый процесс пропал"
        print(f"# звук {self.device.name}: {why}, пишу сам", file=sys.stderr, flush=True)
        try:
            with self.device.recorder(samplerate=RATE) as rec:
                first = rec.record(numframes=RATE // 10)[:, 0]  # разрыв - по первому куску, как у Feeder
                gap = int((time.time() - t0) * RATE) - len(first) - sent
                if gap > 0:
                    conn.sendall(bytes(4 * gap))
                conn.sendall(first.astype("<f4").tobytes())
                while not self.stop.is_set():
                    conn.sendall(rec.record(numframes=RATE // 10)[:, 0].astype("<f4").tobytes())
        except OSError:
            raise
        except SystemExit as e:  # устройство отказало, как в Feeder
            _device_failed(self, conn, e)

    def close(self):
        self.stop.set()
        self.thread.join(timeout=2)
        if self.server:  # ffmpeg так и не подключился: поток ещё ждёт его
            self.server.close()


def hold_sources(settings):
    """Источники звука у фонового процесса: (соединение, {подпись: путь журнала}) или None."""
    if os.environ.get("BORMO_NO_SERVER"):
        return None
    from ..client import server

    sources, labels = [], {}
    if settings["mic"]:
        sources.append("mic")
        labels["mic"] = MIC_TRACK
    if settings["speaker"]:
        sources.append("out")
        labels["out"] = THEM_TRACK
    if not sources:
        return None
    try:
        # "как в bormo" - с переменными этой команды: у фонового процесса окружение своё
        held = server.listen(sources=sources, raw=True,
                             mic=os.environ.get("BORMO_MIC") if settings["mic"] == AUTO else settings["mic"],
                             speaker=(os.environ.get("BORMO_SPEAKER") if settings["speaker"] == AUTO
                                      else settings["speaker"]))
    except SystemExit as e:
        print(f"# фоновый процесс: {e}, пишу сам", file=sys.stderr)
        return None
    if not held:
        return None
    _, paths, conn = held
    return conn, {labels[kind]: Path(path) for kind, path in paths.items()}


def command(settings, target, feeders=None, screens_in=None):
    """Команда ffmpeg; feeders - [Feeder или JournalFeeder] для звуковых входов (иначе Linux - pulse).

    screens_in - Wayland: [(подпись, ширина, высота, x, y, канал y4m)] от портала.
    """
    videos = [s[:5] for s in screens_in] if screens_in else video_inputs(settings)
    sounds = audio_inputs(settings)
    queue = input_queue()
    cmd = [programs.path("ffmpeg"), "-hide_banner", "-loglevel", "error", "-stats", "-n"]
    filters = []
    for i, (name, w, h, x, y) in enumerate(videos):
        size = f"{w // 2 * 2}x{h // 2 * 2}"  # x264 с yuv420p требует чётных размеров: теряется не больше пикселя
        if screens_in:
            # время кадра - по часам: GStreamer отдаёт кадры, когда они есть, дорожки не расходятся
            cmd += queue + ["-use_wallclock_as_timestamps", "1", "-f", "yuv4mpegpipe", "-i", str(screens_in[i][5])]
            if w % 2 or h % 2:
                filters.append(f"[{i}:v]crop={w // 2 * 2}:{h // 2 * 2}:0:0[v{i}]")
        elif WINDOWS:
            cmd += queue + ["-f", "gdigrab", "-framerate", str(settings["fps"]), "-offset_x", str(x),
                            "-offset_y", str(y), "-video_size", size, "-i", "desktop"]
        elif MACOS:
            # avfoundation не отдаёт yuv420p, nv12 - ближайший к нему
            cmd += queue + ["-f", "avfoundation", "-capture_cursor", "1", "-pixel_format", "nv12",
                            "-framerate", str(settings["fps"]), "-i", f"Capture screen {name}:none"]
        else:
            cmd += queue + ["-f", "x11grab", "-framerate", str(settings["fps"]), "-video_size", size,
                            "-i", f"{os.environ['DISPLAY']}+{x},{y}"]
    for i, (_, device, _) in enumerate(sounds):
        if feeders:
            cmd += ["-f", "f32le", "-ar", str(RATE), "-ch_layout", "mono", "-i", feeders[i].url()]
        else:
            cmd += queue + ["-f", "pulse", "-channels", "1", "-i", device.id]
    maps, titles = [], []
    for i, video in enumerate(videos):
        maps += ["-map", f"[v{i}]" if any(f.endswith(f"[v{i}]") for f in filters) else f"{i}:v"]
        titles += [f"-metadata:s:v:{i}", f"title={video[0]}"]
    for i, sound in enumerate(sounds):
        maps += ["-map", f"{len(videos) + i}:a"]
        titles += [f"-metadata:s:a:{i}", f"title={sound[0]}"]
    if settings["mix"] and len(sounds) == 2:
        a, b = len(videos), len(videos) + 1
        filters.append(f"[{a}:a][{b}:a]amix=inputs=2:normalize=0[all]")
        maps += ["-map", "[all]"]
        titles += [f"-metadata:s:a:{len(sounds)}", f"title={MIX_TRACK}"]
    if filters:
        cmd += ["-filter_complex", ";".join(filters)]
    cmd += maps + titles
    if videos:
        # zerolatency: иначе x264 отстаёт на десятки кадров, ffmpeg придерживает звук до видео и при остановке
        # теряет накопленное - до 2,4 с конца разговора (#254)
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency", "-crf", str(settings["crf"]),
                "-pix_fmt", "yuv420p"]
    if sounds:
        cmd += ["-c:a", "libopus", "-b:a", "48k"]
    return cmd + [str(target)], videos, sounds


def write_pid(target):
    path = pid_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"pid": os.getpid(), "target": str(target)}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def clear_pid():
    """Убрать свою отметку (не чужую: вторая запись могла начаться позже)."""
    try:
        if json.loads(pid_path().read_text(encoding="utf-8")).get("pid") == os.getpid():
            pid_path().unlink(missing_ok=True)
    except (OSError, ValueError, AttributeError):
        pass


def request_stop(wait_s=STOP_WAIT_S):
    """`bormo record --stop`: остановить идущую запись и дождаться, пока файл допишется."""
    info = running()
    if not info:
        stop_path().unlink(missing_ok=True)  # просьба без записи не нужна
        print("запись не идёт", file=sys.stderr)
        return 1
    stop_path().touch()
    deadline = time.monotonic() + wait_s
    pid = int(info["pid"])
    while time.monotonic() < deadline:
        # что это bormo, running() уже проверил: дальше хватит отметки и номера (в Windows проверка
        # процесса - запуск PowerShell, на каждые 0.2 с её не делать)
        if not pid_path().exists() or not models.pid_alive(pid):
            print(f"запись остановлена: {info.get('target')}", file=sys.stderr)
            return 0
        time.sleep(0.2)
    print(f"запись останавливается, файл ещё дописывается: {info.get('target')} (pid {info['pid']})",
          file=sys.stderr)
    return 0


def key_pressed():
    """Windows: нажата q. В Linux q читает сам ffmpeg."""
    import msvcrt

    while msvcrt.kbhit():
        if msvcrt.getwch().lower() in ("q", "й"):
            return True
    return False


def stop_asked():
    """Пришла просьба bormo record --stop (и снята)."""
    if stop_path().exists():
        stop_path().unlink(missing_ok=True)
        return True
    return False


def wait(proc, feeders):
    """Ждать конца записи; q, Ctrl+C, TERM, HUP и --stop закрывают файл правильно."""
    asked = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: asked.set())
    if hasattr(signal, "SIGHUP"):
        # терминал закрыли: остановить запись, а не умереть и оставить ffmpeg писать дальше -
        # в macOS он в своей сессии (#153) и сам сигнал терминала не получит
        signal.signal(signal.SIGHUP, lambda *_: asked.set())
    stopped = False
    kill_at = None
    grace = 0.0  # до этого времени ждём, что ffmpeg получил Ctrl+C сам
    with contextlib.ExitStack() as stack:
        keys = None
        if MACOS:  # ffmpeg в своей сессии q с терминала не прочитает: читает bormo, как в Windows
            from .avrecord import Keys

            keys = stack.enter_context(Keys())
        while True:
            try:
                try:
                    return proc.wait(timeout=0.3)
                except subprocess.TimeoutExpired:
                    pass
                if stop_asked():
                    asked.set()
                if WINDOWS and sys.stdin.isatty() and key_pressed():
                    asked.set()
                if keys and keys.pressed():
                    asked.set()
            except KeyboardInterrupt:
                asked.set()
                if not (WINDOWS or MACOS) and not grace:
                    # Ctrl+C в терминале ffmpeg получил сам и закрывает файл. Но сигнал мог прийти только
                    # этому процессу (kill -INT, остановка средой агента): через секунду - передать самим.
                    # В macOS ffmpeg в своей сессии (#153): передать сразу
                    grace = time.monotonic() + 1
            if kill_at and time.monotonic() >= kill_at:
                # macOS: пока не дан ответ на запрос разрешения записи экрана, ffmpeg не отвечает на сигналы
                print("# ffmpeg не остановился сам - снимаю (macOS: дано ли приложению Бормотограф разрешение на запись экрана?)",
                      file=sys.stderr, flush=True)
                native.kill_hosted(proc)
                kill_at = None
            if asked.is_set() and not stopped and time.monotonic() >= grace:
                stopped = True
                kill_at = time.monotonic() + STOP_KILL_S
                if WINDOWS:
                    for feeder in feeders:  # сначала звук: ffmpeg допишет его до конца
                        feeder.close()
                    try:
                        proc.stdin.write(b"q")
                        proc.stdin.close()
                    except OSError:
                        pass
                else:
                    proc.send_signal(signal.SIGINT)  # ffmpeg дописывает и закрывает файл


def need_ffmpeg():
    if programs.which("ffmpeg"):
        return
    if WINDOWS:
        raise SystemExit("нет ffmpeg: winget install Gyan.FFmpeg, затем новое окно терминала")
    if MACOS:
        raise SystemExit("нет ffmpeg: brew install ffmpeg (или macOS 12.3+ - там он не нужен)")
    raise SystemExit("нет ffmpeg: поставьте пакет ffmpeg (pacman, apt, dnf)")


def without_ffmpeg(settings):
    """macOS: писать без ffmpeg (#113) - экран помощником (12.3+) или только звук."""
    return MACOS and (settings["video"] == "none" or native.screen_supported())


def record_av(writer, videos, feeders, settings):
    """macOS без ffmpeg: экраны помощником, звук - feeders прямо в writer; остановка - по порядку."""
    from . import avrecord

    screens = []
    try:
        screens = [avrecord.Screen(writer, i, name, settings["fps"]) for i, (name, *_) in enumerate(videos)]
        return avrecord.wait(screens, stop_asked)
    finally:
        for screen in screens:
            screen.stop()
        for feeder in feeders:  # звук - до конца, потом файл закрывается
            feeder.close()
        writer.close()


def _audio_start(started):
    """Когда началась звуковая дорожка записи (по часам): первое подключение ffmpeg к звуку bormo,
    а не запуск записи - в Windows и macOS (запрос разрешения) между ними бывают секунды."""
    if getattr(JournalFeeder, "wall", None):
        return JournalFeeder.wall
    if Feeder.started is not None:
        return time.time() - (time.monotonic() - Feeder.started)
    return started


def open_screens(settings, keep_token):
    """Wayland: экраны от портала (в первый раз - окно выбора). Новый ключ портала - в
    настройки: прежний одноразовый. -> (портал, [(подпись, ширина, высота, x, y, канал)], каталог)"""
    if not wayland.session():
        raise SystemExit("в настройках экран через портал Wayland, а сеанс не Wayland: bormo record --setup")
    problem = wayland.problem()
    if problem:
        raise SystemExit(problem)
    if not settings.get("portal_token"):
        print("Выберите экраны для записи в окне системы.", file=sys.stderr, flush=True)
    portal = channels = None
    try:
        portal = wayland.Portal()
        portal.open(settings.get("portal_token"))
        if portal.token and keep_token:
            settings["portal_token"] = portal.token
            with contextlib.suppress(OSError, ValueError):
                path = config_path()
                saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {**settings}
                saved["portal_token"] = portal.token
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(saved, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        channels = tempfile.mkdtemp(prefix="bormo-record-")
        screens_in = [(f"экран {i + 1}" if len(portal.streams) > 1 else "экран", w, h, x, y,
                       wayland.fifo(channels, i)) for i, (_node, w, h, x, y) in enumerate(portal.streams)]
    except BaseException as e:  # отмена, таймаут, Ctrl+C в окне выбора, mkfifo: сеанс портала и каналы - убрать
        with contextlib.suppress(Exception):  # ошибка закрытия не заслоняет исходную
            close_screens(portal, [], channels)
        if isinstance(e, wayland.PortalError):
            raise SystemExit(f"экран не получен: {e}") from e
        raise
    return portal, screens_in, channels


def watch_grabber(grab, channel, proc):
    """GStreamer упал - остановить запись: иначе ffmpeg ждал бы его кадров вечно."""
    code = grab.wait()
    # -SIGPIPE - ffmpeg закрыл канал: запись и так заканчивается
    if code and code != -signal.SIGPIPE and proc.poll() is None:
        print(f"\nэкран: GStreamer завершился с кодом {code}, запись останавливается", file=sys.stderr, flush=True)
        with contextlib.suppress(OSError):  # ffmpeg ещё открывает канал - дать ему конец файла
            os.close(os.open(channel, os.O_WRONLY | os.O_NONBLOCK))
        stop_path().touch()


def close_screens(portal, grabbers, channels):
    """Wayland: остановить GStreamer, закрыть сеанс портала, убрать каналы."""
    for grab in grabbers:
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            grab.terminate()
            grab.wait(timeout=5)
    if portal:
        portal.close()
    if channels:
        shutil.rmtree(channels, ignore_errors=True)


def record(reconfigure=False, out=None):
    """bormo record: звук и экраны в файл, пока не остановят; код выхода."""
    if not (sys.platform.startswith("linux") or WINDOWS or MACOS):
        raise SystemExit("bormo record - только в Linux, Windows и macOS")
    busy = running()
    if busy:  # вторая запись затёрла бы отметку первой, и --stop остановил бы не ту (#140)
        raise SystemExit(f"запись уже идёт: {busy.get('target')} (pid {busy['pid']}); "
                         "остановить - bormo record --stop")
    if not MACOS:
        need_ffmpeg()
    settings = _settings(reconfigure)
    use_av = without_ffmpeg(settings)
    if not use_av:
        need_ffmpeg()
    target = _target(settings, out)
    session = _Session(settings, target, use_av)
    session.prepare()
    _announce(target, session.videos, session.sounds, settings)
    stop_path().unlink(missing_ok=True)  # просьба остановить, оставшаяся от прошлой записи
    write_pid(target)
    started = time.time()
    try:
        code = session.run()
    finally:
        clear_pid()
        session.close_screens()
    session.release()
    return _finish(target, code, started, session)


def _settings(reconfigure):
    """Настройки записи: сохранённые или, впервые и с --setup, - вопросами в терминале."""
    path = config_path()
    saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    if not reconfigure and saved is not None:
        return {**DEFAULTS, **saved}
    if not sys.stdin.isatty():
        raise SystemExit("настройки записи не сохранены: один раз запустите bormo record в терминале")
    return setup({**DEFAULTS, **(saved or {})})


def _target(settings, out):
    """Файл записи: -o или call-<дата>-<время>.mkv (.mka - без видео) в каталоге из настроек."""
    if out:
        target = Path(out)
    else:
        folder = Path(settings.get("dir") or videos_dir())
        folder.mkdir(parents=True, exist_ok=True)
        ext = "mka" if settings["video"] == "none" else "mkv"
        target = folder / f"call-{datetime.now():%Y-%m-%d-%H%M%S}.{ext}"
    if target.exists():  # ffmpeg (-n) чужой файл не перезапишет и сразу выйдет
        raise SystemExit(f"файл {target} уже есть: укажите другой в -o")
    return target


def _announce(target, videos, sounds, settings):
    print(f"\nЗапись в {target}", file=sys.stderr)
    for label, w, h, *_ in videos:
        print(f"  видео: {label} {w}x{h}, {settings['fps']} кадров/с", file=sys.stderr)
    for label, _, name in sounds:
        print(f"  звук: {label} - {name}", file=sys.stderr)
    if settings["mix"] and len(sounds) == 2:
        print("  звук: вместе", file=sys.stderr)
    print("Предупредите собеседников о записи. Остановить - q или Ctrl+C.\n", file=sys.stderr, flush=True)


def _finish(target, code, started, session):
    """Убрать пустой файл, отметить подсказки агента к записи, сказать, как расшифровать; код выхода."""
    if MACOS and target.exists() and not target.stat().st_size:  # ffmpeg не начал писать: файл открывали мы
        target.unlink()
    if session.writer and code and session.videos and not session.writer.frames_written():
        target.unlink(missing_ok=True)  # экран не дал ни кадра (нет разрешения?)
    if not target.exists():
        return code or 1
    playback.save_said(target, _audio_start(started), time.time())
    print(
        f"\nзаписано: {target}\nрасшифровать: bormo transcribe -o {target.stem}.txt {target}"
        "\n  (несколько собеседников - ещё --speakers)",
        file=sys.stderr,
    )
    return 0 if code in (0, 255) else code  # 255 - остановлен по q/Ctrl+C


class _Session:
    """Одна запись: источники звука и экрана, писатель файла (PyAV или ffmpeg) и их остановка."""

    def __init__(self, settings, target, use_av):
        self.settings, self.target, self.use_av = settings, target, use_av
        self.keeper = threading.Event()  # запись кончилась: источники фонового процесса больше не держать
        self.hold_conn = None
        self.writer = None
        self.videos, self.sounds, self.feeders = [], audio_inputs(settings), []
        self.portal, self.grabbers, self.screens_in, self.channels = None, [], None, None
        self.cmd = None

    def prepare(self):
        """Источники, писатель и команда ffmpeg - до объявления, что пишется."""
        held = hold_sources(self.settings)
        sinks = self._open_writer()
        if held:  # звук из журналов фонового процесса: тот же захват, что у live
            self.hold_conn, journals = held
            self.feeders = [JournalFeeder(journals[label], device, sink)
                            for (label, device, _), sink in zip(self.sounds, sinks)]
            threading.Thread(target=self._keep, daemon=True).start()
        elif WINDOWS or MACOS:  # ffmpeg звук выхода сам не пишет - звук даёт bormo (ffinput)
            self.feeders = [Feeder(device, sink) for (_, device, _), sink in zip(self.sounds, sinks)]
        if not self.use_av:
            self._prepare_ffmpeg()

    def _open_writer(self):
        """PyAV: файл пишет сам bormo, звук - сразу в него; приёмники звука по дорожкам."""
        if not self.use_av:
            return [None] * len(self.sounds)
        from . import avrecord

        self.videos = video_inputs(self.settings)
        self.writer = avrecord.Writer(self.target, self.videos, self.sounds, self.settings, RATE)
        Feeder.started = self.writer.start()  # время дорожек - от начала записи
        JournalFeeder.wall = time.time()
        return [self.writer.sink(i) for i in range(len(self.sounds))]

    def _prepare_ffmpeg(self):
        if self.settings["video"] == "wayland":
            self.portal, self.screens_in, self.channels = open_screens(self.settings, config_path().exists())
        try:
            self.cmd, self.videos, self.sounds = command(self.settings, self.target, self.feeders, self.screens_in)
        except BaseException:
            self.close_screens()
            raise

    def _keep(self):
        """Рабочий процесс перезапустился - снова взять источники: сторож отдаст те же журналы."""
        while not self.keeper.is_set():
            if self._held_until_closed():  # остановлен намеренно: не поднимать заново, журналы кончатся -
                return  # запись перейдёт на свои устройства
            if not self._hold_again():
                return

    def _held_until_closed(self):
        """Ждать, пока фоновый процесс закроет соединение; True - нарочно (stopped) или запись кончилась."""
        stopped = False
        try:
            while data := self.hold_conn.recv(1024):
                stopped = stopped or b'"stopped"' in data
        except OSError:
            pass
        return self.keeper.is_set() or stopped

    def _hold_again(self):
        """До минуты пробовать снова взять источники у перезапущенного рабочего процесса."""
        deadline = time.time() + 60
        while not self.keeper.is_set() and time.time() < deadline:
            time.sleep(1)
            again = hold_sources(self.settings)
            if again:
                self.hold_conn = again[0]
                return True
        return False

    def run(self):
        """Писать до остановки; код выхода писателя."""
        if self.use_av:
            return record_av(self.writer, self.videos, self.feeders, self.settings)
        proc = self._start_ffmpeg()
        for grab, screen in zip(self.grabbers, self.screens_in or []):
            threading.Thread(target=watch_grabber, args=(grab, screen[5], proc), daemon=True).start()
        return wait(proc, self.feeders)

    def _start_ffmpeg(self):
        if WINDOWS:
            # своя группа процессов: Ctrl+C получает только bormo и останавливает по порядку
            return subprocess.Popen(self.cmd, stdin=subprocess.PIPE, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        if MACOS:
            return self._start_ffmpeg_macos()
        if self.portal:  # GStreamer пишет в каналы, которые откроет ffmpeg
            self.grabbers += [wayland.grabber(self.portal.fd, node, self.settings["fps"], screen[5])
                              for (node, *_), screen in zip(self.portal.streams, self.screens_in)]
        return subprocess.Popen(self.cmd)

    def _start_ffmpeg_macos(self):
        # запись экрана - с разрешения Бормотограф.app, а не терминала (#110); файл открыт здесь и отдан
        # ffmpeg открытым: иначе каталог в "Документах" потребовал бы у приложения доступ к ним (#111)
        fd = os.open(self.target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        try:
            # своя сессия: Ctrl+C терминала получает только bormo и передаёт ffmpeg один раз через
            # host; иначе ffmpeg получал сигнал и от терминала, и пересланный, и после нескольких
            # выходил, не закрыв файл (#153)
            return subprocess.Popen(native.hosted([*self.cmd[:-1], "-f", "matroska", "-fd", str(fd), "fd:"]),
                                    pass_fds=(fd,), start_new_session=True)
        finally:
            os.close(fd)

    def close_screens(self):
        close_screens(self.portal, self.grabbers, self.channels)

    def release(self):
        """Закрыть подачу звука и отдать источники фонового процесса."""
        for feeder in self.feeders:
            feeder.close()
        self.keeper.set()
        if self.hold_conn:
            self.hold_conn.close()  # источники больше не нужны записи
