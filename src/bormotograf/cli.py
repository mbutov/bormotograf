"""Командная строка bormo: разбор ключей и запуск команд. Описания команд, справка и man - clihelp."""

import argparse
import contextlib
import os
import sys
import traceback

from . import clihelp, installed_version
from .commands import mcpsetup
from .commands.report import BUG_FIELDS, IDEA_FIELDS
from .core import fetch, models

INTERRUPTED = "пользователь перебил: ответ оборван, что он сказал - в bormo chat"


def mic_options(parser):
    parser.add_argument("--raw-mic", action="store_true",
                        help="Windows: микрофон без обработки драйвера - его шумоподавление глушит начала фраз")
    parser.add_argument("--typing", action="store_true",
                        help="рядом стучат по клавиатуре: стук не продлевает фразу, она печатается раньше")
    parser.add_argument("--mic-gain", choices=MIC_GAIN, default=None,
                        help="тихий микрофон: auto - усиливать в bormo (по умолчанию), system - подстраивать "
                             "и громкость входа в системе, off - не усиливать (BORMO_MIC_GAIN)")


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


def _speed(value):
    """--speed: число больше нуля; 0 давал тишину с кодом 0, и агент думал, что сказано (#145)."""
    try:
        speed = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"нужно число: {value}") from None
    if not 0 < speed <= 10:
        raise argparse.ArgumentTypeError(f"скорость - больше 0 и до 10: {value}")
    return speed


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
        from .system import uvtool
        from .voice.tts import silero_model

        uvtool.ensure_silero()
        silero_model()
        models.stress()


def main():
    """bormo: непойманная ошибка - в errors.log и подсказка, как сообщить (#166)."""
    try:
        _main()
    except (SystemExit, KeyboardInterrupt, BrokenPipeError):  # сообщение пользователю, Ctrl+C, | head
        raise
    except Exception as e:  # noqa: BLE001 - любая непойманная ошибка: в errors.log и подсказка (#166)
        from .commands.report import record_error

        path = record_error(sys.argv[1:], e)
        traceback.print_exc()
        where = f" в {path}" if path else ""
        print(f"\nошибка bormo записана{where}; сообщить разработчику - bormo report", file=sys.stderr)
        sys.exit(1)


DEVICE = "УСТРОЙСТВО"  # часть имени или id из bormo devices
FILE = "ФАЙЛ"
TEXT = "ТЕКСТ"


ASR_HELP = "модель распознавания: ru-en (GigaAM v4, по умолчанию) или ru (GigaAM v3, только русский)"


def build_parser():
    """Все команды и ключи; описания и примеры команд - clihelp.COMMANDS."""
    clihelp.russian()
    parser = clihelp.Parser(prog="bormo", usage="bormo КОМАНДА [ключи]", description=clihelp.top_description(),
                                     epilog=clihelp.top_epilog(), formatter_class=clihelp.Formatter)
    parser.add_argument("-V", "--version", action="version", version=f"bormotograf {installed_version()}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="КОМАНДА", help=argparse.SUPPRESS)

    def command(name):
        return sub.add_parser(name, prog=f"bormo {name}", description=clihelp.description(name), epilog=clihelp.epilog(name),
                              formatter_class=clihelp.Formatter)

    _device_commands(command)
    _voice_commands(command)
    _file_commands(command)
    _service_commands(command)
    return parser


def _device_commands(command):
    """Команды setup, update, devices, check: модели, обновление, устройства."""
    p = command("setup")
    p.add_argument("--asr", action="append", choices=[*models.ASR, "all"],
                   help=f"{ASR_HELP}; можно несколько, all - все")
    p.add_argument("--voice", action="append", metavar="ГОЛОС", choices=[*models.VOICES, *models.SILERO_VOICES, "all"],
                   help=f"голоса (по умолчанию {models.DEFAULT_VOICE}), можно несколько: Piper - "
                        f"{', '.join(models.VOICES)}, all - все они; голос Silero "
                        f"({', '.join(models.SILERO_VOICES)}) ставит Silero, как --silero")
    p.add_argument("--silero", action="store_true",
                   help="синтез Silero: torch (около 800 МБ на диске), модель на все его голоса (139 МБ) "
                        "и ударения RUAccent (около 220 МБ)")
    p.add_argument("--speakers", action="store_true", help="модель разметки по говорящим (27 МБ)")
    p.add_argument("--full", action="store_true",
                   help="всё: все модели распознавания и голоса Piper, Silero, разметка по говорящим")

    p = command("update")
    p.add_argument("target", nargs="?", metavar="ВЕРСИЯ", help="определённая версия, по умолчанию последняя")
    p.add_argument("--no-agents", action="store_true",
                   help="не обновлять подключения к агентам (скилл, плагин Claude Code, расширения)")
    p.add_argument("--check-period", metavar="СРОК",
                   help="как часто проверять новую версию: 12h, 3d, 2w, 1m (месяц), 0 - не проверять; "
                        "запоминается в ~/.config/bormotograf/config.json, по умолчанию 1d")

    p = command("devices")
    # не mic/speaker: им ниже подставляются BORMO_MIC и BORMO_SPEAKER, а запомнить нужно только названное
    p.add_argument("--mic", dest="set_mic", metavar=DEVICE, help="запомнить микрофон по умолчанию: часть имени или id")
    p.add_argument("--speaker", dest="set_speaker", metavar=DEVICE, help="запомнить выход по умолчанию: часть имени или id")
    p.add_argument("--reset", action="store_true", help="забыть запомненные устройства: как в системе")

    p = command("check")
    p.add_argument("--mic", metavar=DEVICE, help="микрофон: часть имени или id")
    p.add_argument("--speaker", metavar=DEVICE, help="выход: часть имени или id")
    p.add_argument("--seconds", type=float, default=8.0, metavar="СЕКУНД", help="сколько ждать ответа, по умолчанию 8")


def _voice_commands(command):
    """Команды say, serve, stop, chat, live: голос и фоновый процесс."""
    p = command("say")
    p.add_argument("text", nargs="*", metavar="ТЕКСТ", help="что сказать; без него - текст из stdin")
    p.add_argument("--engine", choices=("piper", "silero"), help="по умолчанию - по голосу, без голоса - piper")
    p.add_argument("--voice", metavar="ГОЛОС",
                   help=f"Piper: {', '.join(models.VOICES)}; Silero: {', '.join(models.SILERO_VOICES)}")
    p.add_argument("--speed", type=_speed, default=1.0, metavar="СКОРОСТЬ",
                   help="только Piper, 1.0 - обычная, больше - быстрее")
    p.add_argument("--speaker", metavar=DEVICE, help="выход: часть имени или id")
    p.add_argument("--ssh", metavar="ХОСТ", help="играть на другой машине (Linux)")
    p.add_argument("-o", "--out", metavar=FILE, help="записать в файл вместо воспроизведения: wav, ogg (Opus), mp3, m4a")
    p.add_argument("-n", "--dry-run", action="store_true", help="только напечатать, как текст будет прочитан")
    p.add_argument("--mute-mic", action="store_true",
                   help="выключить микрофон, пока звучит фраза: подсказка на звонке без наушников")
    p.add_argument("--mic", metavar=DEVICE, help="какой микрофон выключать с --mute-mic, по умолчанию тот, что слушает bormo")

    p = command("serve")
    p.add_argument("--stop", action="store_true", help="остановить фоновый процесс")
    p.add_argument("--status", action="store_true", help="запущен ли фоновый процесс")
    p.add_argument("--idle", type=float, metavar="МИНУТ", help="выйти после стольких минут простоя (по умолчанию 30)")
    p.add_argument("--foreground", action="store_true", help="в этом терминале, до Ctrl+C: для отладки")

    command("stop")

    p = command("chat")
    p.add_argument("--asr", choices=models.ASR, help=ASR_HELP)
    p.add_argument("--mic", metavar=DEVICE, help="микрофон: часть имени или id")
    p.add_argument("--ssh", metavar="ХОСТ", help="микрофон другой машины (Linux)")
    p.add_argument("-o", "--out", metavar=FILE, help="дописывать фразы ещё и в файл")
    p.add_argument("--interrupt", action="store_true",
                   help="заговорили, пока агент отвечает (say), - ответ обрывается: без наушников")
    p.add_argument("--voice", metavar="ИМЯ",
                   help="только фразы голосом этого человека из справочника (bormo voices): коллеги рядом не мешают")
    p.add_argument("--speech-events", action="store_true", help=argparse.SUPPRESS)
    mic_options(p)

    p = command("live")
    p.add_argument("--asr", choices=models.ASR, help=ASR_HELP)
    p.add_argument("--mic", metavar=DEVICE, help="ваш микрофон: часть имени или id")
    p.add_argument("--speaker", metavar=DEVICE, help="выход, на котором звучит собеседник: часть имени или id")
    p.add_argument("--me", default="я", metavar="ПОДПИСЬ", help="подпись ваших фраз, по умолчанию \"я\"")
    p.add_argument("--them", default="собеседник", metavar="ПОДПИСЬ",
                   help="подпись фраз собеседников, по умолчанию \"собеседник\"")
    p.add_argument("--ssh", metavar="ХОСТ", help="микрофон и звук выхода другой машины (Linux)")
    p.add_argument("-o", "--out", metavar=FILE, help="дописывать расшифровку ещё и в файл")
    mic_options(p)


def _file_commands(command):
    """Команды record, transcribe, speakers, name, voices: записи и голоса людей."""
    p = command("record")
    p.add_argument("--setup", action="store_true", help="заново спросить, что и откуда писать")
    p.add_argument("--stop", action="store_true", help="остановить идущую запись (файл закроется правильно)")
    p.add_argument("-o", "--out", metavar=FILE,
                   help="файл записи (по умолчанию call-<дата>-<время>.mkv, только звук - .mka, в каталоге из настроек)")

    p = command("transcribe")
    p.add_argument("--asr", choices=models.ASR, help=ASR_HELP)
    p.add_argument("files", nargs="+", metavar=FILE, help="файлы звука или видео")
    p.add_argument("--plain", action="store_true", help="без отметок времени")
    p.add_argument("--speakers", action="store_true", help="разметить по говорящим, знакомых подписать")
    p.add_argument("--num-speakers", type=int, default=0, metavar="ЧИСЛО",
                   help="число говорящих (в записи bormo record - собеседников), по умолчанию - определить")
    p.add_argument("--me", default="я", metavar="ПОДПИСЬ", help="подпись дорожки микрофона в записи bormo record")
    p.add_argument("--them", default="собеседник", metavar="ПОДПИСЬ", help="подпись дорожки собеседников без --speakers")
    p.add_argument("-o", "--out", metavar=FILE, help="файл расшифровки (с --speakers по умолчанию <запись>.txt рядом с записью, "
                                         "если он уже есть - <запись>-2.txt)")

    p = command("speakers")
    p.add_argument("transcript", metavar="РАСШИФРОВКА", help="файл расшифровки transcribe --speakers")
    p.add_argument("--examples", type=int, default=5, metavar="ЧИСЛО", help="реплик каждого говорящего, по умолчанию 5")

    p = command("name")
    p.add_argument("transcript", metavar="РАСШИФРОВКА", help="файл расшифровки transcribe --speakers")
    p.add_argument("pairs", nargs="+", metavar='"Говорящий N=Имя"', help="кого как подписать")

    p = command("voices")
    p.add_argument("--forget", metavar="ИМЯ", help="удалить человека из справочника")
    p.add_argument("--add", nargs=2, metavar=("ИМЯ", "ФАЙЛ"),
                   help="запомнить голос по записи, где говорит только этот человек "
                        "(в записи bormo record - дорожка микрофона)")


def _service_commands(command):
    """Команды agents, report, mcp, help, man: подключение к агентам и справка."""
    p = command("agents")
    what = p.add_mutually_exclusive_group()
    what.add_argument("--install-skill", action="store_true",
                      help="поставить скилл bormo: в ~/.agents/skills и, если есть Claude Code, в его каталог скиллов")
    what.add_argument("--install-mcp", nargs="*", choices=list(mcpsetup.AGENTS), metavar="АГЕНТ",
                      help="зарегистрировать MCP-сервер bormo в агентах: названных или во всех найденных, кроме тех, "
                           f"где уже есть скилл; агенты - {', '.join(mcpsetup.AGENTS)}")
    what.add_argument("--update", action="store_true",
                      help="обновить подключённое до этой версии bormo (его запускает bormo update)")

    p = command("report")
    p.add_argument("-o", "--out", metavar=FILE, help="файл отчёта (по умолчанию reports/report-<время>.md в каталоге bormotograf)")
    p.add_argument("--open", action="store_true", help="открыть форму задачи на GitHub в браузере")
    p.add_argument("--idea", action="store_true", help="улучшение: только форма задачи, без отчёта")
    p.add_argument("--title", default="", metavar=TEXT, help="заголовок задачи")
    for option, (_, label) in {**BUG_FIELDS, **IDEA_FIELDS}.items():
        p.add_argument(f"--{option}", default="", metavar=TEXT, help=f"поле формы \"{label}\"")

    command("mcp")

    p = command("help")
    p.add_argument("topic", nargs="?", metavar="КОМАНДА", help="команда; без неё - все команды")

    p = command("man")
    p.add_argument("--roff", action="store_true", help="напечатать исходник страницы (roff)")


def _main():
    _utf8_console()
    parser = build_parser()
    args = parser.parse_args()
    if args.command in ("help", "man"):
        sys.exit(_help(parser, args))
    _prepare(parser, args)
    from .commands import update

    if args.command == "update":
        sys.exit(_update(parser, args))
    update.notify(installed_version(), args.command)
    code = COMMANDS[args.command](parser, args)
    if code is not None:
        sys.exit(code)


def _utf8_console():
    """Windows: вывод и текст для say из канала (PowerShell 7, агенты) - в UTF-8, а не в кодировке системы."""
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")


def _help(parser, args):
    if args.command == "help":
        return clihelp.show_help(parser, args.topic)
    return clihelp.show_man(parser, installed_version(), args.roff)


def _prepare(parser, args):
    """Страница man рядом с программой, модель распознавания и устройства из переменных окружения."""
    if args.command != "mcp":  # страница man - рядом с программой и той же версии, что она
        clihelp.refresh(parser, installed_version())
    if getattr(args, "asr", None) and args.command != "setup":  # у setup - список моделей
        os.environ["BORMO_ASR"] = args.asr
    elif hasattr(args, "asr") and os.environ.get("BORMO_ASR") not in (None, "", *models.ASR):
        # у команд с распознаванием: фоновому процессу негодное имя уходило бы с каждой фразой
        parser.error(f"BORMO_ASR={os.environ['BORMO_ASR']}: нет такой модели распознавания, "
                     f"есть: {', '.join(models.ASR)}")
    # устройства из переменных подставляются здесь: фоновый процесс запущен другой командой,
    # и в его окружении этих переменных нет (или остались чужие)
    if getattr(args, "mic", None) is None and hasattr(args, "mic"):
        args.mic = os.environ.get("BORMO_MIC") or None
    if getattr(args, "speaker", None) is None and hasattr(args, "speaker"):
        args.speaker = os.environ.get("BORMO_SPEAKER") or None


def _update(parser, args):
    from .commands import update

    if args.check_period is not None:
        if args.target:
            parser.error("--check-period - без версии")
        return update.set_check_period(args.check_period)
    return update.run(installed_version(), args.target, agents=not args.no_agents)


def _setup(parser, args):
    try:
        setup(args.asr, args.voice, args.silero, args.speakers, args.full)
    except OSError as e:  # нет сети: сообщение, а не трассировка (#145)
        raise SystemExit(f"не удалось скачать модели: {e}\n"
                         "проверьте сеть и место на диске; зеркало Hugging Face - переменная HF_ENDPOINT") from None
    print(f"bormotograf {installed_version()}, модели в {fetch.hub_cache()} и {models.home()}")


def _devices(parser, args):
    from .system.audio import list_devices, remember

    if args.set_mic or args.set_speaker or args.reset:
        for line in remember(args.set_mic, args.set_speaker, args.reset):
            print(line)
    else:
        list_devices()


def _check(parser, args):
    from .commands.check import run

    if not 1 <= args.seconds <= 60:
        parser.error("--seconds - от 1 до 60")
    return run(args.mic, args.speaker, args.seconds)


def _dry_run_accentor(engine):
    """Ударения RUAccent для say --dry-run: только у Silero и только уже скачанные."""
    if engine != "silero":
        return None
    from .voice.stress import Accentor

    return Accentor(download=False)


def _say(parser, args):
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
        from .system import uvtool
        from .voice.tts import silero_model

        uvtool.ensure_silero()
        silero_model()
        models.stress()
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


def _serve(parser, args):
    from .client import server

    if args.stop:
        return server.stop()
    if args.status:
        return server.status()
    if args.foreground:
        from .service.daemon import serve

        return serve(args.idle)
    return server.start(args.idle)


def _stop(parser, args):
    from .commands.stopall import stop_all

    return stop_all()


def _chat(parser, args):
    from .commands.talk import chat

    if args.voice:
        models.embedding()  # модель отпечатков скачать здесь, с выводом в терминал
    chat(args.mic, args.ssh, args.out, mic_flags(args), args.interrupt, args.voice, args.speech_events)


def _live(parser, args):
    from .commands.live import live

    live(args.mic, args.speaker, args.me, args.them, args.out, args.ssh, mic_flags(args))


def _record(parser, args):
    from .commands.record import record, request_stop

    return request_stop() if args.stop else record(args.setup, args.out)


def _transcribe(parser, args):
    from .voice.transcribe import transcribe

    _ensure_readable(args.files)
    transcribe(args.files, not args.plain, args.speakers, args.num_speakers, args.out, args.me, args.them)


def _speakers(parser, args):
    from .voice.speakers import show

    with _readable(args.transcript):
        show(args.transcript, args.examples)


def _name(parser, args):
    from .voice.speakers import name

    with _readable(args.transcript):
        name(args.transcript, args.pairs)


def _voices(parser, args):
    from .voice.speakers import add_voice, list_voices

    if args.add:
        with _readable(args.add[1]):
            add_voice(*args.add)
    else:
        list_voices(args.forget)


def _agents(parser, args):
    from .commands.agents import run

    return run(args.update, args.install_skill, args.install_mcp)


def _report(parser, args):
    from .commands.report import run

    fields, other = (IDEA_FIELDS, BUG_FIELDS) if args.idea else (BUG_FIELDS, IDEA_FIELDS)
    wrong = [f"--{option}" for option in other if getattr(args, option)]
    if wrong:
        parser.error(f"{', '.join(wrong)} - {'без' if args.idea else 'только с'} --idea")
    form = {field: getattr(args, option) for option, (field, _) in fields.items()}
    return run(args.out, args.open, args.idea, args.title, form)


def _mcp(parser, args):  # stdout занят протоколом, сообщение о новой версии - в stderr
    from .mcp import serve

    return serve()


# обработчик команды: (parser, args) -> код выхода или None (0)
COMMANDS = {"setup": _setup, "devices": _devices, "check": _check, "say": _say, "serve": _serve, "stop": _stop,
            "chat": _chat, "live": _live, "record": _record, "transcribe": _transcribe, "speakers": _speakers,
            "name": _name, "voices": _voices, "agents": _agents, "report": _report, "mcp": _mcp}

if __name__ == "__main__":
    main()
