"""Микрофон выключен, пока звучит подсказка агента: `bormo say --mute-mic`.

На звонке без наушников подсказку агента из динамиков слышит микрофон, а с
ним и собеседники. С --mute-mic микрофон на время фразы выключается в
системе (не в приложении звонка) и после неё возвращается в прежнее
состояние: выключенный пользователем остаётся выключенным. Пока агент
говорит, собеседники не слышат и пользователя.

Выключается микрофон, который слушает bormo (--mic, BORMO_MIC, по умолчанию -
вход гарнитуры), а с --ssh - микрофон по умолчанию на той машине (Linux).
Linux (PulseAudio, PipeWire) и --ssh - `pactl set-source-mute`, Windows и
macOS - API системы (sysmute.py).

Надёжность: команду, которая вернёт микрофон, фоновый процесс отдаёт сторожу
и пишет в файл (muted.json). Упал рабочий процесс - микрофон возвращает
сторож; упал и сторож - следующий запуск фонового процесса.
"""

import json
import os
import subprocess
import sys
import threading

from . import models, sysmute

TAIL_S = 0.4  # после фразы: отражения в комнате ещё доходят до микрофона
UNMUTE_TRIES, UNMUTE_PAUSE_S = 3, 0.5  # включить микрофон после фразы - с повторами
# LC_ALL=C: pactl переводит ответ ("Mute: да" в русской локали), а состояние читается по "yes"
PACTL = "LC_ALL=C XDG_RUNTIME_DIR=/run/user/$(id -u) pactl"


STATE_LOCK = threading.Lock()  # muted.json пишут и say --mute-mic, и --mic-gain system
NATIVE = None  # prefix: микрофон этой машины через API системы (Windows, macOS), а не pactl
NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}


def supported(host=None):
    return bool(host) or sys.platform.startswith("linux") or sysmute.supported()

# ssh к другой машине (--ssh): недоступная машина - отказ за 10 с, а не через минуты по TCP;
# оборванная связь замечается за 15 с (три проверки по 5 с), захват и воспроизведение не висят (#211).
# "--": значение --ssh, начинающееся с "-", - имя машины, а не параметр ssh (-oProxyCommand=...)
SSH = ["ssh", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=3", "--"]


def target(mic=None, host=None):
    """Нужный микрофон: (prefix, source).

    prefix - аргументы до "pactl ..." ([] - здесь, [*SSH, host] - там) или
    NATIVE; source - имя источника PulseAudio или id устройства.
    """
    if host:
        return [*SSH, host], "@DEFAULT_SOURCE@"
    from . import audio

    source = audio.microphone(mic or os.environ.get("BORMO_MIC")).id
    return ([] if sys.platform.startswith("linux") else NATIVE), source


def _pactl(prefix, *args):
    if prefix:  # по ssh: одна строка для удалённой оболочки
        return [*prefix, " ".join([PACTL, *args])]
    return ["pactl", *args]


def is_muted(prefix, source):
    if prefix is NATIVE:
        return sysmute.is_muted(source)
    # без перевода (LC_ALL=C, по ssh - в PACTL): в русской локали pactl отвечает "Mute: да", и
    # выключенный пользователем микрофон считался бы включённым - после фразы мы включили бы его сами
    # код выхода и сам ответ - проверять: упавшие pactl или ssh дают пустой вывод, и он читался бы
    # как "включён" - bormo выключил бы и включил микрофон вслепую
    out = subprocess.run(_pactl(prefix, "get-source-mute", source), capture_output=True, text=True,
                         timeout=10, check=True, env={**os.environ, "LC_ALL": "C"}).stdout.strip().lower()
    if out.endswith(("yes", "да")):
        return True
    if out.endswith(("no", "нет")):
        return False
    raise subprocess.SubprocessError(f"pactl get-source-mute: непонятный ответ {out!r}")


def set_muted(prefix, source, muted):
    if prefix is NATIVE:
        sysmute.set_muted(source, muted)
        return
    subprocess.run(_pactl(prefix, "set-source-mute", source, "1" if muted else "0"), check=True,
                   capture_output=True, timeout=10)


def restore_command(prefix, source):
    if prefix is NATIVE:
        return sysmute.unmute_command(source)
    return _pactl(prefix, "set-source-mute", source, "0")


# --- отметка "выключен нами": переживает падение процессов ---------------------


def _state():
    return models.home() / "muted.json"


def _load():
    try:
        return json.loads(_state().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def remember(key, command):
    """Команда, которая вернёт микрофон: выключенный (say --mute-mic) или его громкость
    (--mic-gain system, ключ "volume:...")."""
    with STATE_LOCK:
        data = _load()
        data[key] = command
        models.write_json(_state(), data)


def forget(key):
    with STATE_LOCK:
        data = _load()
        if key not in data:
            return
        data.pop(key)
        _save(data)


def _save(data):
    """Записать отметку (под STATE_LOCK): пустая - файла нет."""
    if data:
        models.write_json(_state(), data)
    else:
        _state().unlink(missing_ok=True)


def active():
    """Микрофон сейчас выключен нами (say --mute-mic) или не возвращён после сбоя."""
    return any(not key.startswith("volume:") for key in _load())


def _run_restore(command):
    """Выполнить команду из отметки: None - вернула (код 0), иначе - что пошло не так."""
    try:
        done = subprocess.run(command, capture_output=True, timeout=10, check=False, **NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as e:
        return str(e)
    if done.returncode == 0:
        return None
    lines = (done.stderr or b"").decode(errors="replace").strip().splitlines()
    return f"код {done.returncode}" + (f": {lines[-1]}" if lines else "")


def restore_all():
    """Вернуть все микрофоны, выключенные нами, и их громкость (--mic-gain system) после сбоя.

    Из отметки уходит только то, что вернулось (команда с кодом 0), остальное
    ждёт следующей попытки: ноутбук для --ssh выключен, PulseAudio ещё не
    поднялся. Команды идут без STATE_LOCK (каждая - до 10 с), а отметка
    перечитывается под ним: записи, добавленные remember() за это время, не
    пропадают. Возвращает, сколько вернули.
    """
    with STATE_LOCK:
        data = _load()
    restored = {}
    for key, command in data.items():
        problem = _run_restore(command)
        if problem is None:
            restored[key] = command
        else:
            print(f"# не удалось вернуть микрофон ({key}), отметка осталась до следующей попытки: {problem}",
                  file=sys.stderr, flush=True)
    if not restored:
        return 0
    with STATE_LOCK:
        data = _load()
        for key, command in restored.items():
            if data.get(key) == command:  # remember() за это время записал другую команду - её оставить
                data.pop(key)
        _save(data)
    return len(restored)


class Muted:
    """Контекст: микрофон выключен на время фразы, потом - как было."""

    def __init__(self, mic=None, host=None, notify=None):
        self.mic, self.host, self.notify = mic, host, notify  # notify(key, command|None) - сторожу
        self.active = False
        self.problem = None  # что пошло не так: фоновый процесс отдаёт это команде say, а она - агенту

    def _fail(self, problem):
        self.problem = problem
        print(f"# {problem}", file=sys.stderr, flush=True)

    def __enter__(self):
        if not supported(self.host):
            self._fail("--mute-mic: в этой системе микрофон не выключить, фраза звучит с включённым")
            return self
        try:
            self.prefix, self.source = target(self.mic, self.host)
            try:
                if is_muted(self.prefix, self.source):
                    return self  # выключил пользователь - так и оставить
            except (OSError, subprocess.SubprocessError) as e:
                self._fail(f"не удалось узнать, включён ли микрофон, - его не трогаю, фраза звучит с ним: {e}")
                return self
            self.key = f"{self.host or 'local'}:{self.source}"
            command = restore_command(self.prefix, self.source)
            remember(self.key, command)  # сначала отметка, потом выключение
            if self.notify:
                self.notify(self.key, command)
            try:
                set_muted(self.prefix, self.source, True)
            except (OSError, subprocess.SubprocessError):
                # не выключили - и возвращать нечего: оставшаяся отметка позже включила бы
                # микрофон, который пользователь к тому времени выключил сам
                forget(self.key)
                if self.notify:
                    self.notify(self.key, None)
                raise
            self.active = True
        except (OSError, subprocess.SubprocessError) as e:
            self._fail(f"не удалось выключить микрофон, фраза звучит с включённым: {e}")
        return self

    def __exit__(self, *exc):
        if not self.active:
            return False
        import time

        time.sleep(TAIL_S)
        for attempt in range(UNMUTE_TRIES):  # сбой ssh или pactl бывает разовым, а без повтора микрофон
            try:                             # остался бы выключенным до выхода рабочего процесса
                set_muted(self.prefix, self.source, False)
                break
            except (OSError, subprocess.SubprocessError) as e:
                if attempt == UNMUTE_TRIES - 1:
                    self._fail(f"не удалось включить микрофон после фразы, он остался выключенным: {e}")
                    return False
                time.sleep(UNMUTE_PAUSE_S)
        forget(self.key)
        if self.notify:
            self.notify(self.key, None)
        return False
