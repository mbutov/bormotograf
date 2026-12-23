"""Ответ на другой машине (`--ssh`, #224): помощник bormotograf там играет звук кусками.

Звук ответа уходит на ту машину кусками целиком, разрезанный по паузам речи:
первый короткий, чтобы начать быстро, следующие докачиваются, пока играет
текущий. Зависание сети короче куска не рвёт звук, а не успевший кусок даёт
паузу на паузе речи. Играет помощник `bormotograf play` (native/play.rs):
отметки "начал" и "доиграл" - с той машины, а оборванный ответ (перебили,
ssh упал) смолкает там сразу.

Если на той машине стоит bormo (`uv tool install`) и его помощник совпадает с
нужным по хешу, берётся он. Иначе нужный помощник копируется в каталог bormo
той машины (~/.cache/bormotograf/helper) под именем с хешем: файл этой
машины, если система та же, иначе - из пакета bormotograf-native той же версии
с PyPI (скачивается один раз в каталог bormo этой машины).
"""

import hashlib
import shlex
import subprocess
import sys
import threading
import time
import zipfile
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import numpy as np

from . import models, native
from .ssh import SSH

TRANSPORT_RATE = 24000  # выше - по сети вдвое больше байт, а речь не звучит лучше
FIRST_PIECE_S = (1.0, 2.5)  # первый кусок - короткий: ответ начинается быстро
PIECE_S = (3.0, 6.0)  # следующие: успевают докачаться, пока играет предыдущий
PAUSE_FRAME_S = 0.02  # резать - по самому тихому кадру такой длины в окне
STOP_S = 0.5  # перебили: звук на той машине смолкает не позже (буфер устройства и сеть)
QUIT_WAIT_S = 2.0  # после закрытия stdin помощник выходит сам за столько, иначе - kill
SSH_TIMEOUT_S = 120  # проверка и копирование помощника: медленная сеть, но не вечно
HELPER_DIR = "${XDG_CACHE_HOME:-$HOME/.cache}/bormotograf/helper"
# помощник bormo, поставленного на той машине `uv tool install`
INSTALLED = "${XDG_DATA_HOME:-$HOME/.local/share}/uv/tools/bormotograf/lib/python3*/site-packages/bormotograf_native/bormotograf"
PYPI = "https://pypi.org/pypi/bormotograf-native/{version}/json"
WHEEL_TAGS = {("Linux", "x86_64"): "manylinux2014_x86_64", ("Linux", "aarch64"): "manylinux2014_aarch64"}

_helpers = {}  # машина -> путь помощника там, уже проверен в этом процессе
_helpers_lock = threading.Lock()


def play(audio, rate, host, stop=None, on_start=None):
    """Сыграть float32-звук на машине host; True - замолчал по stop, не доиграв.

    on_start(t) - один раз, когда (по часам этой машины) пришла отметка "начал".
    """
    stop = stop or threading.Event()
    samples, rate = to_transport(audio, rate)
    command = [*SSH, host, f"{shlex.quote(helper(host))} play --rate {rate}"]
    proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    session = _Session(proc, on_start)
    threading.Thread(target=session.send, args=(pieces(samples, rate),), daemon=True).start()
    try:
        return session.wait(stop, host)
    finally:
        session.close()


class _Session:
    """Один ответ: куски - в stdin помощника, отметки - из его stdout."""

    def __init__(self, proc, on_start):
        self.proc, self.on_start = proc, on_start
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
            self.proc.stdin.close()  # помощник после end stdin не читает, а ssh получит конец ввода
        except (BrokenPipeError, ValueError, OSError):  # закрыли (перебили) или ssh вышел
            pass

    def _read_marks(self):
        for line in self.proc.stdout:
            mark = line.strip()
            if mark == b"start" and self.on_start:
                self.on_start(time.time())
            elif mark == b"end":
                self.ended.set()

    def wait(self, stop, host):
        """Ждать "доиграл", выхода ssh или stop; True - перебили."""
        while not self.ended.is_set() and self.proc.poll() is None:
            if stop.wait(0.05):
                return True
        self.reader.join(1)
        if not self.ended.is_set():
            reason = self.proc.stderr.read().decode(errors="replace").strip().splitlines()[-1:] or [""]
            raise SystemExit(f"воспроизведение по ssh на {host} не удалось (код {self.proc.returncode}) {reason[0]}")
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
    system, machine = _remote_platform(host)
    binary = _binary_for(system, machine)
    digest = hashlib.sha256(binary).hexdigest()
    target = f"{HELPER_DIR}/bormotograf-{digest[:16]}"
    present = _present(host, target, digest)
    if present:
        return present
    print(f"# копирую помощник bormotograf на {host}", file=sys.stderr, flush=True)
    return _ssh(host, f'd="{HELPER_DIR}"; f="{target}"; mkdir -p "$d" && cat > "$f.tmp" && chmod +x "$f.tmp" '
                      f'&& mv "$f.tmp" "$f" && find "$d" -name "bormotograf-*" ! -name "${{f##*/}}" -delete '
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
    import json
    import tempfile

    with models.urlopen(PYPI.format(version=wanted), 30) as response:
        files = json.load(response)["urls"]
    match = [f for f in files if tag in f["filename"]]
    if not match:
        raise SystemExit(f"--ssh: на PyPI нет помощника bormotograf-native {wanted} для {tag}")
    with tempfile.TemporaryDirectory() as tmp:
        wheel = Path(tmp) / match[0]["filename"]
        models.download(match[0]["url"], wheel, match[0]["digests"]["sha256"])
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

