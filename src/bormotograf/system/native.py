"""Помощник bormotograf (пакет bormotograf-native, Rust, каталог native/): то, что требует API системы (#104).

Ставится с bormotograf в любой системе, лежит в пакете bormotograf_native, а не в каталоге
команд окружения: там bormo и bormotograf - команды самого bormotograf (#119).
Каждая возможность - своя команда помощника, работает он, пока открыт его stdin:

* `tap` - звук выхода в macOS 14.2+ без BlackHole (Core Audio process tap): в
  stdout float32 моно с запрошенной частотой, непрерывно, в тишине - нули;
* `screen` - экран в macOS 12.3+ (ScreenCaptureKit): кадры NV12 с отметкой
  времени, их кодирует и пишет в файл bormo record (avrecord.py, #113);
* `devices`, `mic` - устройства и запись входа во всех трёх ОС (#232):
  перечень - audio.py, запись - mic_recorder (в macOS - от имени приложения).

Разрешения macOS (микрофон, запись системного звука, запись экрана) получает
приложение Бормотограф.app (#110): помощник собирает его из себя (`bormotograf app`), и через него
запускаются фоновый процесс и запись экрана (`bormotograf host`). Подпись приложения -
ad-hoc, своя у каждой сборки помощника: после его обновления macOS спросит
заново. Помощник выходит, только когда менялся (#112), с версией bormo этого
выпуска (#114), а следующие выпуски bormo ставят его же.
Пока пользователь не ответил на запрос, звука нет.

BORMO_NATIVE - путь к помощнику (разработка), BORMO_NATIVE=off - не брать его.
"""

import functools
import os
import signal
import subprocess
import sys
import threading

import numpy as np

from ..core import helper

NAME = "bormotograf"
TAP_NAME = "звук выхода (process tap)"
STDERR_DRAIN_S = 1  # дочитать stderr вышедшего помощника: в последних строках - причина


def path():
    """Путь к помощнику или None."""
    return helper.path()


def library():
    """Файл библиотеки sherpa-onnx: модели помощник считает ею."""
    found = helper.library()
    if found is None:
        raise SystemExit("нет библиотеки sherpa-onnx (пакет sherpa-onnx-core): переустановите bormotograf")
    return found


def required():
    """Путь к помощнику; нет его - SystemExit."""
    return helper.required()


@functools.cache
def supports(feature):
    """Есть помощник, и он умеет feature в этой системе (`bormotograf supports FEATURE`)."""
    helper = path()
    if helper is None:
        return False
    try:
        return subprocess.run([str(helper), "supports", feature], capture_output=True, timeout=10,
                              check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def screen_supported():
    """Экран помощником (macOS 12.3+, ScreenCaptureKit)."""
    return sys.platform == "darwin" and supports("screen")


def screen_command(display, fps):
    """Команда помощника: кадры экрана display (номер, как в bormo record) в stdout, от имени приложения."""
    return hosted([str(path()), "screen", "--display", str(display), "--fps", str(fps)])


@functools.cache
def app():
    """macOS: программа приложения Бормотограф.app (собирает его помощник, macos/app.rs); None - не macOS,
    уже от его имени или не собралось."""
    if sys.platform != "darwin" or path() is None:
        return None
    return helper.run("app").stdout.decode("utf-8").strip() or None


def hosted(cmd):
    """macOS: команда от имени Бормотограф.app - разрешения спросят у него, а не у терминала; иначе как есть."""
    exe = app()
    return [exe, "host", "--", *cmd] if exe else list(cmd)


def kill_hosted(proc):
    """Снять запущенное через hosted() вместе с командой: kill достаётся только посреднику host,
    а под ним ещё host, перезапущенный от имени приложения, и сама команда."""
    if sys.platform == "darwin":
        for pid in descendants(proc.pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:  # уже вышел
                pass
    proc.kill()


def descendants(pid):
    """Все потомки процесса (по ps), дети раньше внуков."""
    out = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True, check=False).stdout
    children = {}
    for line in out.splitlines():
        child, _, parent = line.strip().partition(" ")
        if child.isdigit() and parent.strip().isdigit():
            children.setdefault(int(parent), []).append(int(child))
    found, queue = [], [pid]
    while queue:
        for child in children.get(queue.pop(0), []):
            found.append(child)
            queue.append(child)
    return found


class StreamRecorder:
    """Звук из процесса: float32 моно в его stdout, пока открыт его stdin; record(numframes) - массив
    (кадры, 1)."""

    what = "звука"

    def __init__(self, cmd):
        self.cmd = cmd
        self.proc = None
        self.errors = []

    def __enter__(self):
        self.proc = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.drain = threading.Thread(target=self._drain, daemon=True)
        self.drain.start()
        return self

    def _drain(self):
        for raw in self.proc.stderr:
            line = raw.decode("utf-8", errors="replace").strip()
            if line:
                if not line.startswith("#"):
                    self.errors[:] = [*self.errors[-4:], line]
                print(line if line.startswith("#") else f"# {line}", file=sys.stderr, flush=True)

    def record(self, numframes):
        size = numframes * 4
        data = self.proc.stdout.read(size)
        if len(data) < size:
            code = self.proc.wait()
            self.drain.join(STDERR_DRAIN_S)  # иначе причина ("устройство отказало") ещё не прочитана (#248)
            reason = "; ".join(e.removeprefix("помощник: ") for e in self.errors) or f"код выхода {code}"
            raise SystemExit(f"захват {self.what} прервался: {reason}")
        return np.frombuffer(data, dtype="<f4").astype(np.float32).reshape(-1, 1)  # (кадры, каналы)

    def __exit__(self, *exc):
        try:
            self.proc.stdin.close()  # закрытый stdin - сигнал помощнику закончить
        except OSError:  # помощник уже вышел: труба закрыта с той стороны
            pass
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            kill_hosted(self.proc)  # под host - ещё процесс с микрофоном от имени приложения (#137)
            self.proc.wait()
        self.drain.join(STDERR_DRAIN_S)
        self.proc.stdout.close()
        self.proc.stderr.close()
        return False


class TapRecorder(StreamRecorder):
    """Звук выхода помощником (process tap), от имени приложения."""

    what = "звука выхода"

    def __init__(self, rate):
        super().__init__(hosted([str(path()), *source_args(TapDevice(), rate)]))


def source_args(device, rate, raw=False):
    """Источник и его параметры для помощника: `mic` или, для process tap, `tap`.

    Звук выхода (isloopback) - `--loopback`; raw - микрофон Windows без обработки драйвера.
    """
    if isinstance(device, TapDevice):
        return ["tap", "--rate", str(rate)]
    args = ["mic", "--device", str(device.id), "--rate", str(rate)]
    if device.isloopback:
        args.append("--loopback")
        if device.follow_default:
            args.append("--follow-default")
    elif raw:
        args.append("--raw")
    return args


def mic_recorder(device, rate, raw=False):
    """Запись входа помощником (`bormotograf mic`): float32 моно с частотой rate.

    В macOS - от имени приложения: разрешение на микрофон спросят у "Бормотографа" (#111).
    """
    recorder = StreamRecorder(hosted([str(required()), *source_args(device, rate, raw)]))
    recorder.what = f"звука {device.name}"
    return recorder


class TapDevice:
    """Звук выхода помощником (process tap) - вместо loopback-устройства (name, id, isloopback, recorder)."""

    name = TAP_NAME
    id = "process-tap"
    isloopback = True

    def recorder(self, samplerate, channels=1, blocksize=None, raw=False):
        if channels != 1:
            raise ValueError("помощник пишет только моно")
        return TapRecorder(samplerate)
