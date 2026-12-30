"""Обработчики команд bormo, которые ещё на Python (#236).

Командную строку разбирает помощник (native/bormotograf/src/cli) и запускает этот модуль:
python -m bormotograf.handlers КОМАНДА '{"values": {...}, "recorded": "..."}'
values - значения ключей по именам, recorded - командная строка без текста и личного для журнала ошибок.
"""

import argparse
import json
import sys
import traceback

from .core import helper


def main():
    """Команда bormo: непойманная ошибка - в errors.log и подсказка, как сообщить (#166)."""
    command, request = sys.argv[1], json.loads(sys.argv[2])
    try:
        sys.exit(run(command, request["values"]))
    except (SystemExit, KeyboardInterrupt, BrokenPipeError):  # сообщение пользователю, Ctrl+C, | head
        raise
    except Exception:  # noqa: BLE001 - любая непойманная ошибка: в errors.log и подсказка (#166)
        path = helper.record_failure(request["recorded"], traceback.format_exc())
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


def _stop(args):
    from .commands.stopall import stop_all

    return stop_all()


def _record(args):
    from .commands.record import record, request_stop

    return request_stop() if args.stop else record(args.setup, args.out)


def _mcp(args):  # stdout занят протоколом, сообщение о новой версии - в stderr
    from .mcp import serve

    return serve()


# обработчик команды: значения ключей -> код выхода или None (0)
COMMANDS = {"stop": _stop, "record": _record, "mcp": _mcp}

if __name__ == "__main__":
    main()
