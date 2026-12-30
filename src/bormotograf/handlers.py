"""Обработчики команд bormo, которые ещё на Python (#236).

Командную строку разбирает помощник (native/bormotograf/src/cli) и запускает этот модуль:
python -m bormotograf.handlers КОМАНДА '{"values": {...}, "recorded": "..."}'
values - значения ключей по именам, recorded - командная строка без текста и личного для журнала ошибок.
"""

import argparse
import contextlib
import json
import os
import sys
import traceback

from . import installed_version
from .core import models

INTERRUPTED = "пользователь перебил: ответ оборван, что он сказал - в bormo chat"
MIC_GAIN = ("auto", "system", "off")


def mic_flags(args):
    """Флаги микрофона из --raw-mic, --typing и --mic-gain (BORMO_MIC_GAIN)."""
    flags = []
    gain = args.mic_gain or os.environ.get("BORMO_MIC_GAIN") or "auto"
    if gain not in MIC_GAIN:
        raise SystemExit(f"BORMO_MIC_GAIN={gain}: можно {', '.join(MIC_GAIN)}")
    if gain != "auto":
        flags.append({"off": "nogain", "system": "sysgain"}[gain])
    if args.raw_mic:
        if sys.platform != "win32" or args.ssh:
            print("# --raw-mic действует только на микрофоне Windows", file=sys.stderr)
        else:
            flags.append("raw")
    if args.typing:
        flags.append("typing")
    return flags


@contextlib.contextmanager
def _readable(path):
    """Файл не прочитать - сообщение, а не трассировка (#145).

    Ошибка самого файла (нет его, нет прав, не текст) - "не прочитать" или "не записать"; другие
    ошибки ввода-вывода команды (сеть при загрузке модели) - как есть, с их текстом."""
    try:
        yield
    except (OSError, UnicodeDecodeError) as e:
        filename = getattr(e, "filename", None)
        same = filename is None or os.path.normcase(os.path.abspath(filename)) == os.path.normcase(os.path.abspath(path))
        if not same and not isinstance(e, UnicodeDecodeError):  # не этот файл: сеть, модель - своим текстом
            raise SystemExit(f"{e}") from None
        what = "не записать" if isinstance(e, PermissionError) and os.path.isfile(path) else "не прочитать"
        raise SystemExit(f"{what} {path}: {_file_error_reason(e, path)}") from None
    except Exception as e:
        from .voice.audiofile import Unreadable

        if isinstance(e, Unreadable):  # не звук и не видео (#232)
            raise SystemExit(f"не прочитать {path}: {e}") from None
        raise


FILE_ERROR_REASONS = (
    (FileNotFoundError, "нет такого файла"),
    (IsADirectoryError, "это каталог, а не файл"),
    (PermissionError, "нет прав"),
    (UnicodeDecodeError, "не текст в UTF-8"),
)


def _file_error_reason(error, path):
    """Причина ошибки файла по-русски, без "[Errno 2]" и повтора пути (#238).

    Каталог в Windows открывается с PermissionError, поэтому каталог проверяется до типа ошибки."""
    if os.path.isdir(path):
        return "это каталог, а не файл"
    for kind, reason in FILE_ERROR_REASONS:
        if isinstance(error, kind):
            return reason
    return getattr(error, "strerror", None) or str(error)


def _ensure_readable(paths):
    """Входные файлы открываются до загрузки моделей: опечатка в имени - сразу, а не после скачивания (#238)."""
    for path in paths:
        with _readable(path), open(path, "rb"):
            pass


def setup(asr=None, voices=None, silero=False, speakers=False, full=False):
    """bormo setup: модели по группам (#127). Скачивается только недостающее.

    Без ключей - модель распознавания (BORMO_ASR или по умолчанию), детектор речи и голос по
    умолчанию. --voice заменяет голос по умолчанию; голос Silero ставит torch и модель Silero.
    """
    asr = list(models.ASR) if full or "all" in (asr or ()) else asr or [None]
    voices = voices or [models.DEFAULT_VOICE]
    piper = list(models.VOICES) if full or "all" in voices else [v for v in voices if v in models.VOICES]
    for name in dict.fromkeys(asr):
        models.gigaam(name)
    models.vad()
    for name in dict.fromkeys(piper):
        models.voice(name)
    if speakers or full:
        models.embedding()
    if silero or full or any(v in models.SILERO_VOICES for v in voices):
        from .voice.silero import prepare

        prepare()


def main():
    """Команда bormo: непойманная ошибка - в errors.log и подсказка, как сообщить (#166)."""
    command, request = sys.argv[1], json.loads(sys.argv[2])
    try:
        sys.exit(run(command, request["values"]))
    except (SystemExit, KeyboardInterrupt, BrokenPipeError):  # сообщение пользователю, Ctrl+C, | head
        raise
    except Exception as e:  # noqa: BLE001 - любая непойманная ошибка: в errors.log и подсказка (#166)
        from .commands.report import record_error

        path = record_error(request["recorded"], e)
        traceback.print_exc()
        where = f" в {path}" if path else ""
        print(f"\nошибка bormo записана{where}; сообщить разработчику - bormo report", file=sys.stderr)
        sys.exit(1)


def run(command, values):
    """Выполнить команду с этими значениями ключей: код выхода или None (0)."""
    from .commands import update

    _utf8_console()
    if command != "update":
        update.notify(installed_version(), command)
    return COMMANDS[command](argparse.Namespace(**values))


def _utf8_console():
    """Windows: вывод и текст для say из канала (PowerShell 7, агенты) - в UTF-8, а не в кодировке системы."""
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")


def _update(args):
    from .commands import update

    if args.check_period is not None:
        return update.set_check_period(args.check_period)
    return update.run(installed_version(), args.target, agents=not args.no_agents)


def _setup(args):
    try:
        setup(args.asr, args.voice, args.silero, args.speakers, args.full)
    except OSError as e:  # нет сети: сообщение, а не трассировка (#145)
        raise SystemExit(f"не удалось скачать модели: {e}\n"
                         "проверьте сеть и место на диске; зеркало Hugging Face - переменная HF_ENDPOINT") from None
    found = models.listing()
    print(f"bormotograf {installed_version()}, модели в {found['hub']} и {found['home']}")


def _devices(args):
    from .system.audio import list_devices, remember

    if args.set_mic or args.set_speaker or args.reset:
        for line in remember(args.set_mic, args.set_speaker, args.reset):
            print(line)
    else:
        list_devices()


def _check(args):
    from .commands.check import run

    return run(args.mic, args.speaker, args.seconds)


def _dry_run_accentor(engine):
    """Ударения RUAccent для say --dry-run: только у Silero и только уже скачанные."""
    if engine != "silero":
        return None
    from .voice.stress import Accentor

    return Accentor()


def _say(args):
    from .client import server
    from .voice.speech import speakable
    from .voice.tts import engine_text, resolve

    args.engine, args.voice = resolve(args.engine, args.voice)
    text = " ".join(args.text) or sys.stdin.read()
    if args.dry_run:
        print(engine_text(args.engine, text, _dry_run_accentor(args.engine)))
        return
    out = _say_target(args.out)
    if args.engine == "silero":  # torch и модель - здесь, с выводом в терминал, а не в фоновом процессе
        from .voice.silero import prepare

        prepare()
    if not speakable(text).strip():  # нечего произносить (эмодзи, разметка) - и не играть тишину
        print("say: нечего произносить", file=sys.stderr)
        return
    with server.OutputFile(out) as written:
        answer = server.answer(cmd="say", text=text, engine=args.engine, voice=args.voice, speed=args.speed,
                               speaker=args.speaker, ssh=args.ssh, out=written.path, mute_mic=args.mute_mic,
                               mic=args.mic)
        if answer is None:
            written.cancel()
    if answer is None:
        from .commands.talk import say

        answer = {"note": say(text, args.engine, args.voice, args.speed, args.speaker, args.ssh, out, args.mute_mic,
                              args.mic)}
    if answer.get("note"):  # --mute-mic: микрофон не выключился - агент должен это знать; без фонового - так же (#141)
        print(f"внимание: {answer['note']}")
    if answer.get("interrupted"):  # chat --interrupt: пользователь заговорил
        print(INTERRUPTED)


def _say_target(out):
    """-o: полный путь файла звука или None; не звук или занят - SystemExit."""
    if not out:
        return None
    from .client import server
    from .voice.tts import AUDIO_SUFFIXES

    out = os.path.abspath(out)
    if os.path.splitext(out)[1].lower() not in AUDIO_SUFFIXES:  # раньше молча писался WAV
        raise SystemExit(f"-o: файл звука - {', '.join(AUDIO_SUFFIXES)}")
    server.check_target(out)
    return out


def _serve(args):
    from .client import server

    if args.stop:
        return server.stop()
    if args.status:
        return server.status()
    if args.foreground:
        return server.foreground(args.idle)
    return server.start(args.idle)


def _stop(args):
    from .commands.stopall import stop_all

    return stop_all()


def _chat(args):
    from .commands.talk import chat

    if args.voice:
        models.embedding()  # модель отпечатков скачать здесь, с выводом в терминал
    chat(args.mic, args.ssh, args.out, mic_flags(args), args.interrupt, args.voice, args.speech_events)


def _live(args):
    from .commands.live import live

    live(args.mic, args.speaker, args.me, args.them, args.out, args.ssh, mic_flags(args))


def _record(args):
    from .commands.record import record, request_stop

    return request_stop() if args.stop else record(args.setup, args.out)


def _transcribe(args):
    from .voice.transcribe import transcribe

    _ensure_readable(args.files)
    transcribe(args.files, not args.plain, args.speakers, args.num_speakers, args.out, args.me, args.them)


def _speakers(args):
    from .voice.speakers import show

    with _readable(args.transcript):
        show(args.transcript, args.examples)


def _name(args):
    from .voice.speakers import name

    with _readable(args.transcript):
        name(args.transcript, args.pairs)


def _voices(args):
    from .voice.speakers import add_voice, list_voices

    if args.add:
        with _readable(args.add[1]):
            add_voice(*args.add)
    else:
        list_voices(args.forget)


def _agents(args):
    from .commands.agents import run

    return run(args.update, args.install_skill, args.install_mcp)


def _report(args):
    from .commands.report import BUG_FIELDS, IDEA_FIELDS, run

    fields = IDEA_FIELDS if args.idea else BUG_FIELDS
    form = {field: getattr(args, option) for option, (field, _) in fields.items()}
    return run(args.out, args.open, args.idea, args.title, form)


def _mcp(args):  # stdout занят протоколом, сообщение о новой версии - в stderr
    from .mcp import serve

    return serve()


# обработчик команды: значения ключей -> код выхода или None (0)
COMMANDS = {"setup": _setup, "update": _update, "devices": _devices, "check": _check, "say": _say, "serve": _serve, "stop": _stop,
            "chat": _chat, "live": _live, "record": _record, "transcribe": _transcribe, "speakers": _speakers,
            "name": _name, "voices": _voices, "agents": _agents, "report": _report, "mcp": _mcp}

if __name__ == "__main__":
    main()
