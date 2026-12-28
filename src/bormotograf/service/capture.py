"""Процесс захвата звука: одно устройство -> журнал (journal.py).

python -m bormotograf.service.capture ИСТОЧНИК КАТАЛОГ [--spec УСТРОЙСТВО] [--ssh ХОСТ] [--raw]

ИСТОЧНИК - mic (микрофон, или микрофон другой машины по --ssh) или out (то,
что играет на выходе). Процесс нарочно маленький: ни моделей, ни
распознавания, только кадры в журнал - падать в нём нечему.

Заканчивает работу, когда закрыт stdin (запустивший процесс пропал или
закрыл его): микрофон не остаётся открытым без хозяина. Ошибку устройства
пишет в журнал (файл error), чтобы рабочий процесс сказал о ней клиентам.
"""

import argparse
import sys
import threading


def main():
    parser = argparse.ArgumentParser(prog="bormotograf.service.capture")
    parser.add_argument("kind", choices=("mic", "out"))
    parser.add_argument("path")
    parser.add_argument("--spec")
    parser.add_argument("--ssh")
    parser.add_argument("--raw", action="store_true", help="микрофон Windows без обработки драйвера")
    args = parser.parse_args()
    if sys.platform == "win32":
        sys.stderr.reconfigure(encoding="utf-8")

    from ..system import journal, native, procs

    stop = threading.Event()

    def watch_parent():
        sys.stdin.read()  # EOF - хозяина нет
        stop.set()

    threading.Thread(target=watch_parent, daemon=True).start()
    procs.stop_on_term()
    writer = None
    try:
        from .hub import open_device

        name, frames = open_device(args.kind, args.spec, args.ssh, args.raw)
        writer = journal.Writer(args.path, name, journal.CAPTURE_RATE)
        native.StreamRecorder.on_notice = writer.note
        for item in frames(stop):
            # звук другой машины - со временем конца кадра по её отметке (#224)
            frame, t = item if isinstance(item, tuple) else (item, None)
            writer.write(frame, t)
    except KeyboardInterrupt:
        pass
    except BaseException as e:  # noqa: BLE001 - нет устройства и т.п.
        message = str(e) if isinstance(e, SystemExit) else f"{type(e).__name__}: {e}"
        if writer:
            writer.fail(message)
        else:
            journal.fail(args.path, message)
        return 1
    finally:
        if writer:
            writer.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
