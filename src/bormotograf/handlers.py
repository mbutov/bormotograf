"""Обработчики команд bormo, которые ещё на Python (#236).

Командную строку разбирает помощник (native/bormotograf/src/cli) и запускает этот модуль:
python -m bormotograf.handlers КОМАНДА '{"values": {...}, "recorded": "..."}'
values - значения ключей по именам, recorded - командная строка без текста и личного для журнала ошибок.
"""

import argparse
import json
import sys
import traceback

from . import installed_version
from .core import models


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
    _utf8_console()
    return COMMANDS[command](argparse.Namespace(**values))


def _utf8_console():
    """Windows: вывод в канал (PowerShell 7, агенты) - в UTF-8, а не в кодировке системы."""
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")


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


def _stop(args):
    from .commands.stopall import stop_all

    return stop_all()


def _record(args):
    from .commands.record import record, request_stop

    return request_stop() if args.stop else record(args.setup, args.out)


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
COMMANDS = {"setup": _setup, "update": _update, "stop": _stop, "record": _record, "agents": _agents,
            "report": _report, "mcp": _mcp}

if __name__ == "__main__":
    main()
