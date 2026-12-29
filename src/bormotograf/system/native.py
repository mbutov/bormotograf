"""Помощник bormotograf (пакет bormotograf-native, Rust, каталог native/): то, что требует API системы (#104).

Ставится с bormotograf в любой системе, лежит в пакете bormotograf_native, а не в каталоге
команд окружения: там bormo и bormotograf - команды самого bormotograf (#119).
Каждая возможность - своя команда помощника, работает он, пока открыт его stdin:

* `tap` - звук выхода в macOS 14.2+ без BlackHole (Core Audio process tap): в
  stdout float32 моно с запрошенной частотой, непрерывно, в тишине - нули;
* `screen` - экран в macOS 12.3+ (ScreenCaptureKit): кадры NV12 с отметкой
  времени, их кодирует и пишет в файл bormo record (avrecord.py, #113);
* `devices`, `mic`, `play` - устройства, запись входа и воспроизведение во
  всех трёх ОС (#232): перечень - audio.py, запись - mic_recorder (в macOS -
  от имени приложения), воспроизведение - remote.play_with.

Разрешения macOS (микрофон, запись системного звука, запись экрана) получает
приложение Бормотограф.app (#110): bormo собирает его из помощника в
~/Library/Application Support/bormotograf и запускает через него фоновый
процесс и запись экрана (`bormotograf host`). Подпись приложения -
ad-hoc, своя у каждой сборки помощника: после его обновления macOS спросит
заново. Помощник выходит, только когда менялся (#112), с версией bormo этого
выпуска (#114), а следующие выпуски bormo ставят его же.
Пока пользователь не ответил на запрос, звука нет.

BORMO_NATIVE - путь к помощнику (разработка), BORMO_NATIVE=off - не брать его.
"""

import functools
import hashlib
import os
import plistlib
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path

import numpy as np

from .. import PACKAGE_DIR

NAME = "bormotograf"
TAP_NAME = "звук выхода (process tap)"
APP = "Бормотограф.app"
APP_ID = "io.github.mbutov.bormotograf"
NOTICE = "# внимание: "  # строка помощника для пользователя: сменился выход, вынут микрофон (#247)
STDERR_DRAIN_S = 1  # дочитать stderr вышедшего помощника: в последних строках - причина
ICON = PACKAGE_DIR / "assets" / "Bormotograf.icns"
NO_HELPER = ("нет помощника bormotograf (пакет bormotograf-native): без него bormo не слышит и не играет "
             "звук - переустановите bormotograf")


def path():
    """Путь к помощнику или None."""
    override = os.environ.get("BORMO_NATIVE")
    if override:
        return None if override == "off" else Path(override)
    try:
        from bormotograf_native import EXECUTABLE
    except ImportError:  # помощника нет в этой системе
        return None
    return EXECUTABLE if EXECUTABLE.is_file() else None


def required():
    """Путь к помощнику; нет его - SystemExit."""
    helper = path()
    if helper is None:
        raise SystemExit(NO_HELPER)
    return helper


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


def tap_supported():
    """Звук выхода помощником (macOS 14.2+)."""
    return supports("tap")


def screen_supported():
    """Экран помощником (macOS 12.3+, ScreenCaptureKit)."""
    return sys.platform == "darwin" and supports("screen")


def screen_command(display, fps):
    """Команда помощника: кадры экрана display (номер, как в bormo record) в stdout, от имени приложения."""
    return hosted([str(path()), "screen", "--display", str(display), "--fps", str(fps)])


def app_root():
    return Path.home() / "Library" / "Application Support" / "bormotograf"


def helper_version():
    """Версия помощника, а не bormo: помощник выходит не с каждым bormo (#112, #114). Подпись
    приложения ad-hoc зависит от Info.plist, и с версией bormo она менялась бы с каждым выпуском -
    macOS спрашивала бы заново."""
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("bormotograf-native")
    except PackageNotFoundError:  # помощник из BORMO_NATIVE, при разработке
        return "0"


def info_plist():
    version = helper_version()
    return {
        "CFBundleIdentifier": APP_ID,
        "CFBundleName": "Бормотограф",
        "CFBundleDisplayName": "Бормотограф",
        "CFBundleExecutable": NAME,
        "CFBundleIconFile": ICON.stem,
        "CFBundlePackageType": "APPL",
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleShortVersionString": version,
        "CFBundleVersion": version,
        "LSMinimumSystemVersion": "11.0",
        "LSUIElement": True,  # без значка в Dock: фоновый помощник
        # тексты запросов разрешений; без описания микрофона macOS не даст его вовсе
        "NSMicrophoneUsageDescription": "Бормотограф распознаёт вашу речь на этом компьютере, без облака.",
        "NSAudioCaptureUsageDescription": "Бормотограф слышит собеседников в звонке, чтобы расшифровать или записать его.",
    }


@functools.cache
def app():
    """macOS: исполняемый файл Бормотограф.app или None (не macOS, нет помощника, не собралось)."""
    if sys.platform != "darwin":
        return None
    helper = path()
    if helper is None:
        return None
    try:
        return _build_app(helper)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"# приложение {APP} не собралось, разрешения спросят у терминала: {e}", file=sys.stderr, flush=True)
        return None


def _build_app(helper):
    """Собрать приложение из помощника, если его нет или помощник, Info.plist, иконка с тех пор сменились."""
    import fcntl

    root = app_root()
    bundle = root / APP
    exe = bundle / "Contents" / "MacOS" / NAME
    plist = plistlib.dumps(info_plist())
    digest = hashlib.sha256(helper.read_bytes() + plist + ICON.read_bytes()).hexdigest()
    stamp = root / f"{APP}.sha256"  # не внутри приложения: лишний файл ломает подпись

    def fresh():
        return exe.is_file() and stamp.is_file() and stamp.read_text(encoding="utf-8").strip() == digest

    if fresh():
        return exe
    root.mkdir(parents=True, exist_ok=True)
    with open(root / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # два процесса bormo разом собирают одно приложение по очереди
        if fresh():
            return exe
        _remove_stale(root)
        tmp = root / f".{APP}.{os.getpid()}"
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            (tmp / "Contents" / "MacOS").mkdir(parents=True)
            (tmp / "Contents" / "Resources").mkdir()
            shutil.copy2(helper, tmp / "Contents" / "MacOS" / NAME)
            (tmp / "Contents" / "Info.plist").write_bytes(plist)
            shutil.copy2(ICON, tmp / "Contents" / "Resources" / ICON.name)
            subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", str(tmp)], check=True,
                           capture_output=True, timeout=60)
            old = root / f".{APP}.old.{os.getpid()}"
            if bundle.exists():
                bundle.rename(old)  # запущенное из старого приложения работает дальше
            tmp.rename(bundle)
            stamp.write_text(digest + "\n", encoding="utf-8")
            shutil.rmtree(old, ignore_errors=True)
        finally:  # codesign упал: недособранное приложение не оставлять (#154)
            shutil.rmtree(tmp, ignore_errors=True)
    return exe


def _remove_stale(root):
    """Остатки сборок приложения от процессов, которые умерли посреди неё (#154)."""
    from ..core import models

    for leftover in root.glob(f".{APP}.*"):
        pid = leftover.name.rsplit(".", 1)[-1]
        if pid.isdigit() and int(pid) != os.getpid() and not models.pid_alive(int(pid)):
            shutil.rmtree(leftover, ignore_errors=True)


def in_app():
    """macOS: процесс уже работает от имени приложения (запущен через host, BORMO_NATIVE_APP - от него)."""
    return bool(os.environ.get("BORMO_NATIVE_APP"))


def hosted(cmd):
    """macOS: команда от имени Бормотограф.app - разрешения спросят у него, а не у терминала; иначе как есть."""
    exe = None if in_app() else app()
    return [str(exe), "host", "--", *cmd] if exe else list(cmd)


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


def capture_command(journal, name, source):
    """Команда помощника: источник source (source_args или remote.source_args) - в журнал звука (#235)."""
    command = [str(required()), "capture", "--journal", str(journal), "--name", name, *source]
    return command if source[0] == "remote" else hosted(command)  # разрешения нужны только своим устройствам


def helper_error(stderr, code):
    """Причина сбоя помощника из его stderr, без приставки "помощник: "."""
    lines = [line.strip() for line in stderr.decode("utf-8", errors="replace").splitlines() if line.strip()]
    if not lines:
        return f"помощник bormotograf вышел с кодом {code}"
    return lines[-1].removeprefix("помощник: ")


class TapDevice:
    """Звук выхода помощником (process tap) - вместо loopback-устройства (name, id, isloopback, recorder)."""

    name = TAP_NAME
    id = "process-tap"
    isloopback = True

    def recorder(self, samplerate, channels=1, blocksize=None, raw=False):
        if channels != 1:
            raise ValueError("помощник пишет только моно")
        return TapRecorder(samplerate)
