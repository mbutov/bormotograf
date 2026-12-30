"""Звук другой машины (`--ssh`, #224): помощник bormotograf там играет ответ кусками и
пишет микрофон и выход с отметками времени. Тем же протоколом помощник играет и
на этой машине (play_with, audio.play).

Звук ответа уходит на ту машину кусками целиком, разрезанный по паузам речи:
первый короткий, чтобы начать быстро, следующие докачиваются, пока играет
текущий. Зависание сети короче куска не рвёт звук, а не успевший кусок даёт
паузу на паузе речи. Играет помощник `bormotograf play` (native/play.rs):
отметки "начал" и "доиграл" - с той машины, а оборванный ответ (перебили,
ssh упал) смолкает там сразу.

Микрофон и выход той машины помощник (`bormotograf listen`) отдаёт блоками в
LISTEN_RATE с отметкой времени той машины. Часы двух машин сводятся по самой
малой разнице "пришло минус отмечено" за OFFSET_WINDOW_S: сеть звук только
задерживает, поэтому минимум - это расхождение часов без задержки сети, и
зависания не сдвигают время фраз. Звук поднимается до частоты журнала здесь.

Если на той машине стоит bormo (`uv tool install`) и его помощник совпадает с
нужным по хешу, берётся он. Иначе нужный помощник копируется в каталог bormo
той машины (~/.cache/bormotograf/helper) под именем с хешем: файл этой
машины, если система та же, иначе - из пакета bormotograf-native той же версии
с PyPI (скачивается один раз в каталог bormo этой машины).
"""

import collections
import hashlib
import shlex
import struct
import subprocess
import sys
import threading
import time
import zipfile
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import numpy as np

from ..core import fetch, models
from . import native
from .ssh import SSH

TRANSPORT_RATE = 24000  # выше - по сети вдвое больше байт, а речь не звучит лучше
FIRST_PIECE_S = (1.0, 2.5)  # первый кусок - короткий: ответ начинается быстро
PIECE_S = (3.0, 6.0)  # следующие: успевают докачаться, пока играет предыдущий
PAUSE_FRAME_S = 0.02  # резать - по самому тихому кадру такой длины в окне
STOP_S = 0.5  # перебили: звук на той машине смолкает не позже (буфер устройства и сеть)
START_WAIT_S = 3.0  # звук за столько не начался - сказать, чего он ждёт (#255)
QUIT_WAIT_S = 2.0  # после закрытия stdin помощник выходит сам за столько, иначе - kill
LISTEN_RATE = 16000  # микрофон по сети: 32 КБ/с вместо 96 при частоте журнала, распознаванию хватает
OFFSET_WINDOW_S = 120  # расхождение часов двух машин - минимум за столько: дрейф часов успевает учесться
# без XDG_RUNTIME_DIR (ssh-сеанс без systemd-logind) сокет PulseAudio и PipeWire не найти:
# каталог пользователя по умолчанию, как делали parec и pacat раньше
RUNTIME_DIR = "XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
SSH_TIMEOUT_S = 120  # проверка и копирование помощника: медленная сеть, но не вечно
HELPER_DIR = "${XDG_CACHE_HOME:-$HOME/.cache}/bormotograf/helper"
# помощник bormo, поставленного на той машине `uv tool install`
INSTALLED = "${XDG_DATA_HOME:-$HOME/.local/share}/uv/tools/bormotograf/lib/python3*/site-packages/bormotograf_native/bormotograf"
PYPI = "https://pypi.org/pypi/bormotograf-native/{version}/json"
PYPI_TIMEOUT_S = 30
WHEEL_TAGS = {("Linux", "x86_64"): "manylinux2014_x86_64", ("Linux", "aarch64"): "manylinux2014_aarch64"}

_helpers = {}  # машина -> путь помощника там, уже проверен в этом процессе
_helpers_lock = threading.Lock()


def play(audio, rate, host, stop=None, on_start=None):
    """Сыграть float32-звук на машине host; True - замолчал по stop, не доиграв.

    on_start(t) - один раз, когда (по часам этой машины) пришла отметка "начал".
    """
    samples, rate = to_transport(audio, rate)
    command = [*SSH, host, f"{RUNTIME_DIR} {shlex.quote(helper(host))} play --rate {rate}"]
    return play_with(command, samples, rate, f"по ssh на {host}", stop or threading.Event(), on_start)


def play_with(command, samples, rate, where, stop, on_start=None, waiting=None):
    """Сыграть int16-звук помощником `bormotograf play` (command - его запуск, здесь или по ssh):
    куски - в его stdin, отметки "начал" и "доиграл" - из stdout. True - замолчал по stop.

    where - где играет, для сообщения об ошибке.
    waiting - что написать в stderr, если звук не начался за START_WAIT_S.
    """
    proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    session = _Session(proc, on_start)
    threading.Thread(target=session.send, args=(pieces(samples, rate),), daemon=True).start()
    try:
        return session.wait(stop, where, waiting)
    finally:
        session.close()


class _Session:
    """Один ответ: куски - в stdin помощника, отметки - из его stdout."""

    def __init__(self, proc, on_start):
        self.proc, self.on_start = proc, on_start
        self.started = threading.Event()
        self.ended = threading.Event()
        self.reader = threading.Thread(target=self._read_marks, daemon=True)
        self.reader.start()

    def send(self, chunks):
        """Куски целиком, затем `end`; ssh упал - его код выхода скажет wait."""
        try:
            for chunk in chunks:
                data = chunk.astype("<i2").tobytes()
                self.proc.stdin.write(f"chunk {len(data)}\n".encode() + data)
                self.proc.stdin.flush()
            self.proc.stdin.write(b"end\n")
            self.proc.stdin.flush()  # stdin - открытым до "доиграл": закрыть раньше - значит перебить
        except (BrokenPipeError, ValueError, OSError):  # закрыли (перебили) или ssh вышел
            pass

    def _read_marks(self):
        for line in self.proc.stdout:
            mark = line.strip()
            if mark == b"start":
                self.started.set()
                if self.on_start:
                    self.on_start(time.time())
            elif mark == b"end":
                self.ended.set()

    def wait(self, stop, where, waiting=None):
        """Ждать "доиграл", выхода помощника (или ssh) или stop; True - перебили."""
        remind_at = time.monotonic() + START_WAIT_S
        while not self.ended.is_set() and self.proc.poll() is None:
            if waiting and not self.started.is_set() and time.monotonic() > remind_at:
                print(waiting, file=sys.stderr, flush=True)
                waiting = None
            if stop.wait(0.05):
                return True
        self.reader.join(1)
        if not self.ended.is_set():
            reason = self.proc.stderr.read().decode(errors="replace").strip().splitlines()[-1:] or [""]
            raise SystemExit(f"воспроизведение {where} не удалось (код {self.proc.returncode}) {reason[0]}")
        return False

    def close(self):
        """Закрыть stdin: помощник замолкает сразу, если ещё играет; не вышел - убить ssh."""
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(QUIT_WAIT_S)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        for pipe in (self.proc.stdout, self.proc.stderr):
            pipe.close()


def listen_command(host, output=False):
    """Команда ssh: микрофон машины host или, с output, звук её выхода - блоками `listen`."""
    return [*SSH, host, f"{RUNTIME_DIR} {shlex.quote(helper(host))} listen --rate {LISTEN_RATE}"
            + (" --output" if output else "")]


def source_args(host, output, rate):
    """Звук машины host для захвата фонового процесса (native.capture_command)."""
    return ["remote", "--rate", str(rate), "--source-rate", str(LISTEN_RATE), "--host", host, "--",
            *listen_command(host, output)]


def frames(host, stop, output=False, rate=LISTEN_RATE, block=None):
    """(кадр float32 в rate по block сэмплов, время конца кадра по часам этой машины) с микрофона
    машины host или, с output, с её выхода; связь оборвалась - SystemExit с причиной."""
    block = block or int(rate * 0.02)
    proc = subprocess.Popen(listen_command(host, output), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    errors = _collect_errors(proc, host)
    clock, rechunk = _Clock(), _Rechunker(LISTEN_RATE, rate, block)
    try:
        while not stop.is_set():
            header = proc.stdout.read(12)
            if len(header) < 12:
                break
            end, size = struct.unpack("<dI", header)
            pcm = proc.stdout.read(size)
            if len(pcm) < size:
                break
            yield from rechunk(np.frombuffer(pcm, "<i2").astype(np.float32) / 32768, clock.local(end))
        if not stop.is_set():
            raise SystemExit(f"захват звука по ssh с {host} прервался: {_reason(proc, errors)}")
    finally:
        _close_listen(proc)


class _Clock:
    """Время этой машины по отметке той: минимум "пришло минус отмечено" за OFFSET_WINDOW_S."""

    def __init__(self):
        self.recent = collections.deque()  # (пришло, разница)

    def local(self, remote_t):
        now = time.time()
        self.recent.append((now, now - remote_t))
        while self.recent[0][0] < now - OFFSET_WINDOW_S:
            self.recent.popleft()
        return remote_t + min(d for _, d in self.recent)


class _Rechunker:
    """Блоки в частоте источника - в кадры по block сэмплов в частоте rate, со временем конца кадра."""

    def __init__(self, source_rate, rate, block):
        self.factor = rate / source_rate
        self.block = block
        self.rate = rate
        self.last = np.zeros(1, np.float32)  # последний сэмпл: стык блоков без ступеньки
        self.pending = np.zeros(0, np.float32)

    def __call__(self, samples, end_t):
        if self.factor != 1:
            joined = np.concatenate([self.last, samples])
            count = int(round(len(samples) * self.factor))
            positions = np.arange(1, count + 1) / self.factor  # в сэмплах источника от прошлого последнего
            self.last = samples[-1:]
            samples = np.interp(positions, np.arange(len(joined)), joined).astype(np.float32)
        self.pending = np.concatenate([self.pending, samples])
        whole = len(self.pending) // self.block * self.block
        for i in range(0, whole, self.block):
            left = len(self.pending) - (i + self.block)  # сэмплов позже конца этого кадра
            yield self.pending[i:i + self.block], end_t - left / self.rate
        self.pending = self.pending[whole:]


def _collect_errors(proc, host):
    """Последние строки stderr ssh и помощника: причина сбоя для клиента, а не только для журнала."""
    errors = []

    def drain():
        for raw in proc.stderr:
            line = raw.decode("utf-8", errors="replace").strip()
            if line:
                errors[:] = [*errors[-4:], line]
                print(f"# ssh {host}: {line}", file=sys.stderr, flush=True)

    threading.Thread(target=drain, daemon=True).start()
    return errors


def _reason(proc, errors):
    try:
        code = proc.wait(5)
    except subprocess.TimeoutExpired:
        code = None
    time.sleep(0.1)  # последние строки stderr
    return "; ".join(errors) or f"код выхода {code}"


def _close_listen(proc):
    """Закрыть stdin - помощник выходит сам; ssh не вышел - TERM, потом KILL (#211)."""
    for pipe in (proc.stdin, proc.stdout):
        try:
            pipe.close()
        except OSError:
            pass
    try:
        proc.wait(QUIT_WAIT_S)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def to_transport(audio, rate):
    """int16 не выше TRANSPORT_RATE: (сэмплы, частота)."""
    audio = np.asarray(audio, dtype=np.float32)
    if rate > TRANSPORT_RATE:
        factor = rate / TRANSPORT_RATE
        width = max(int(round(factor)), 1)
        smooth = np.convolve(audio, np.ones(width, np.float32) / width, mode="same")  # срезать верх перед прореживанием
        count = int(len(audio) / factor)
        audio = np.interp(np.arange(count) * factor, np.arange(len(audio)), smooth).astype(np.float32)
        rate = TRANSPORT_RATE
    return (np.clip(audio, -1, 1) * 32767).astype(np.int16), rate


def pieces(samples, rate):
    """Куски звука, разрезанные по самым тихим местам: первый короче, остальные длиннее."""
    found, start, window = [], 0, FIRST_PIECE_S
    while len(samples) - start > window[1] * rate:
        cut = start + _quietest(samples[start + int(window[0] * rate):start + int(window[1] * rate)], rate)
        cut += int(window[0] * rate)
        found.append(samples[start:cut])
        start, window = cut, PIECE_S
    found.append(samples[start:])
    return found


def _quietest(segment, rate):
    """Начало самого тихого кадра PAUSE_FRAME_S в segment, в сэмплах."""
    frame = max(int(PAUSE_FRAME_S * rate), 1)
    count = len(segment) // frame
    energy = (segment[:count * frame].astype(np.float32).reshape(count, frame) ** 2).sum(axis=1)
    return int(np.argmin(energy)) * frame


def helper(host):
    """Путь помощника на машине host: при первом обращении проверить и, если надо, скопировать."""
    with _helpers_lock:
        if host not in _helpers:
            _helpers[host] = _deliver(host)
        return _helpers[host]


def _deliver(host):
    """Временный файл - свой у каждого процесса: два bormo копируют разом и чужой не трогают."""
    system, machine = _remote_platform(host)
    binary = _binary_for(system, machine)
    digest = hashlib.sha256(binary).hexdigest()
    target = f"{HELPER_DIR}/bormotograf-{digest[:16]}"
    present = _present(host, target, digest)
    if present:
        return present
    print(f"# копирую помощник bormotograf на {host}", file=sys.stderr, flush=True)
    return _ssh(host, f'd="{HELPER_DIR}"; f="{target}"; t="$f.$$.tmp"; mkdir -p "$d" && cat > "$t" && chmod +x "$t" '
                      f'&& mv "$t" "$f" && find "$d" -name "bormotograf-*" ! -name "${{f##*/}}*" -delete '
                      f'&& echo "$f"', data=binary).strip()


def _present(host, target, digest):
    """Путь нужного помощника, уже лежащего на той машине (у bormo или скопированного раньше), или None."""
    listing = _ssh(host, f'for f in "{target}" {INSTALLED}; do [ -x "$f" ] && sha256sum "$f"; done; true')
    for line in listing.splitlines():
        sha, _, path = line.partition("  ")
        if sha == digest:
            return path
    return None


def _remote_platform(host):
    """(система, процессор) той машины, как у `uname -sm`."""
    words = _ssh(host, "uname -sm").split()
    if len(words) != 2:
        raise SystemExit(f"--ssh {host}: не понял систему той машины: {' '.join(words)!r}")
    return words[0], words[1]


def _binary_for(system, machine):
    """Помощник для той системы: свой, если система та же, иначе из пакета с PyPI."""
    import platform

    local = native.path()
    if local and (system, machine) == (platform.system(), platform.machine()):
        return local.read_bytes()
    if (system, machine) not in WHEEL_TAGS:
        raise SystemExit(f"--ssh: на той машине {system} {machine}, ответы по ssh пока - только на Linux "
                         f"x86_64 и aarch64")
    return _wheel_binary(WHEEL_TAGS[system, machine])


def _wheel_binary(tag):
    """Исполняемый файл помощника из пакета bormotograf-native этой версии под платформу tag."""
    try:
        wanted = version("bormotograf-native")
    except PackageNotFoundError:
        raise SystemExit("--ssh: нет пакета bormotograf-native - не знаю, какую версию помощника класть "
                         "на ту машину") from None
    cached = models.home() / "helpers" / f"{wanted}-{tag}" / "bormotograf"
    if not cached.is_file():
        _download_wheel_binary(wanted, tag, cached)
    return cached.read_bytes()


def _download_wheel_binary(wanted, tag, target):
    import tempfile

    files = fetch.json_from(PYPI.format(version=wanted), PYPI_TIMEOUT_S)["urls"]
    match = [f for f in files if tag in f["filename"]]
    if not match:
        raise SystemExit(f"--ssh: на PyPI нет помощника bormotograf-native {wanted} для {tag}")
    with tempfile.TemporaryDirectory() as tmp:
        wheel = Path(tmp) / match[0]["filename"]
        print(f"скачиваю {match[0]['url']} - один раз", file=sys.stderr, flush=True)
        fetch.file(match[0]["url"], wheel, match[0]["digests"]["sha256"])
        with zipfile.ZipFile(wheel) as archive:
            data = archive.read("bormotograf_native/bormotograf")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_target = target.with_suffix(".tmp")
    tmp_target.write_bytes(data)
    tmp_target.replace(target)


def _ssh(host, script, data=None):
    """Вывод sh-скрипта на машине host; ошибка ssh - понятное сообщение."""
    # sh, а не оболочка входа пользователя: в zsh шаблон без совпадений - ошибка всей команды
    # пустой ввод, а не stdin фонового процесса: им сторож следит, жив ли рабочий процесс
    command = [*SSH, host, f"sh -c {shlex.quote(script)}"]
    try:
        result = subprocess.run(command, input=data or b"", capture_output=True, timeout=SSH_TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired:
        raise SystemExit(f"--ssh {host}: машина не ответила за {SSH_TIMEOUT_S} с") from None
    if result.returncode:
        reason = result.stderr.decode(errors="replace").strip().splitlines()[-1:] or [""]
        raise SystemExit(f"--ssh {host}: {reason[0]} (код {result.returncode})")
    return result.stdout.decode(errors="replace")

