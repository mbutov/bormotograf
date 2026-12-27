"""Справка командной строки и man-страница bormo (#171).

Одно описание команд - группа, краткая строка, описание, примеры, раздел
документации - даёт и `bormo --help`, `bormo КОМАНДА --help`, и страницу
bormo(1) (`bormo man`). Ключи описаны в cli.py у самих ключей.

Служебный текст argparse (usage, options, ошибки ключей) - по-русски:
argparse берёт его через gettext, `russian()` подменяет перевод.

man-страница: в Linux и macOS bormo кладёт её в share/man рядом со своим
каталогом программ (uv tool: ~/.local/bin -> ~/.local/share/man/man1), и
`man bormo` находит её без настроек: man ищет страницы рядом с каталогами
PATH. Устаревшую страницу переписывает любая команда новой версии.
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path
from typing import NamedTuple

DOCS = "https://mbutov.github.io/bormotograf/"
ISSUES = "https://github.com/mbutov/bormotograf/issues"
EXAMPLE_COLUMN = 45  # примеры длиннее не выравнивают колонку пояснений
WIDTH = 78  # ширина справки: не шире, даже в широком терминале - так её легче читать
SUMMARY = "распознавание и синтез русской речи на своём компьютере, без облака"


class Command(NamedTuple):
    summary: str  # строка в списке команд
    description: str  # что делает: начало `bormo КОМАНДА --help` и раздела man
    examples: tuple  # (команда, пояснение)
    anchor: str  # раздел документации


GROUPS = (
    ("Голосовой разговор и озвучка", ("chat", "say")),
    ("Звонки и встречи", ("live", "record", "transcribe")),
    ("Кто что сказал", ("speakers", "name", "voices")),
    ("Звук и модели", ("check", "devices", "setup")),
    ("Фоновый процесс", ("serve", "stop")),
    ("Агенты", ("agents", "mcp")),
    ("Сама утилита", ("update", "report", "help", "man")),
)

COMMANDS = {
    "chat": Command(
        "слушать микрофон и печатать фразы: голосовой ввод",
        "Слушает микрофон и печатает каждую фразу строкой \"[ЧЧ:ММ:СС] текст\", как только вы её "
        "договорили: голосовой ввод для агента или терминала. Фразы, пришедшиеся на ответ bormo say, "
        "отбрасываются: это голос агента, а не ваш. Остановить - Ctrl+C.",
        (("bormo chat", "фразы в терминал"),
         ("bormo chat -o фразы.txt", "и в файл"),
         ("bormo chat --interrupt", "без наушников: заговорили - агент замолкает"),
         ("bormo chat --voice \"Иванов Иван\"", "только фразы этого человека"),
         ("bormo chat --ssh user@ноутбук", "микрофон другой Linux-машины")),
        "chat"),
    "say": Command(
        "произнести текст или записать его в звуковой файл",
        "Произносит текст голосом Piper или Silero или записывает его в звуковой файл. Текст - "
        "аргументами или из stdin. Числа, даты, время, валюты и сокращения читаются словами, "
        "--dry-run показывает, как. Ответы нескольких say звучат по очереди.",
        (("bormo say \"Сборка прошла, тесты зелёные\"", "произнести"),
         ("echo текст | bormo say --voice denis", "из stdin, другой голос"),
         ("bormo say -o ответ.ogg \"текст\"", "в файл: wav, ogg, mp3, m4a"),
         ("bormo say --dry-run \"в 15:30 до 5 км\"", "только показать, как прочтёт"),
         ("bormo say --mute-mic \"текст\"", "подсказка на звонке без наушников")),
        "say"),
    "live": Command(
        "расшифровка звонка по ходу: вы и собеседник",
        "Расшифровывает звонок, пока он идёт: ваш микрофон и звук выхода (собеседники в Zoom, Meet, "
        "Teams) отдельно, строки \"[ЧЧ:ММ:СС я|собеседник] текст\". Звук не сохраняется. Фразы, "
        "пришедшиеся на ответ bormo say, отбрасываются. Предупреждайте собеседников о расшифровке. "
        "Остановить - Ctrl+C или сигнал TERM.",
        (("bormo live", "в терминал"),
         ("bormo live -o встреча.txt", "и в файл"),
         ("bormo live --me Иван --them Анна", "свои подписи"),
         ("bormo live --ssh user@ноутбук", "звонок идёт на другой Linux-машине")),
        "live"),
    "record": Command(
        "записать звонок в файл: звук и экраны",
        "Записывает звонок в файл: микрофон, звук собеседников и экраны отдельными дорожками (mkv, "
        "только звук - mka). При первом запуске спрашивает, что и откуда писать. Текста не даёт: "
        "запись расшифровывает bormo transcribe. Остановить - Ctrl+C или bormo record --stop.",
        (("bormo record", "записать"),
         ("bormo record --setup", "заново спросить, что писать"),
         ("bormo record --stop", "остановить из другого окна"),
         ("bormo transcribe --speakers call-2026-12-04-153000.mkv", "потом - расшифровать")),
        "record"),
    "transcribe": Command(
        "распознать файлы: звук и видео",
        "Распознаёт файлы звука и видео (ogg, opus, m4a, aac, mp3, wav, flac, mp4, mkv, mka, webm): "
        "текст с отметками "
        "времени от начала файла. --speakers размечает по говорящим и подписывает знакомых по "
        "голосу. Запись bormo record делится по дорожкам: вы и собеседники.",
        (("bormo transcribe запись.m4a", "текст в терминал"),
         ("bormo transcribe -o встреча.txt встреча.mp4", "в файл"),
         ("bormo transcribe --plain голосовое.ogg", "без отметок времени"),
         ("bormo transcribe --speakers созвон.mp4", "кто что сказал -> созвон.txt")),
        "transcribe"),
    "speakers": Command(
        "говорящие в расшифровке: число реплик и примеры",
        "Показывает говорящих в расшифровке transcribe --speakers: сколько реплик у каждого и "
        "примеры, чтобы понять, кто есть кто, и подписать их bormo name.",
        (("bormo speakers созвон.txt", "говорящие и по 5 реплик"),
         ("bormo speakers --examples 10 созвон.txt", "по 10 реплик")),
        "speakers"),
    "name": Command(
        "подставить имена говорящих и запомнить их голоса",
        "Подставляет в расшифровку имена вместо \"Говорящий N\" и запоминает голоса этих людей: в "
        "следующих расшифровках с --speakers они подписываются сами.",
        (("bormo name созвон.txt \"Говорящий 1=Иванов Иван\" \"Говорящий 2=Петрова Анна\"", ""),),
        "speakers"),
    "voices": Command(
        "справочник знакомых голосов",
        "Справочник людей, которых bormo узнаёт по голосу. Хранятся отпечатки голоса, а не записи.",
        (("bormo voices", "кого bormo знает"),
         ("bormo voices --add \"Иванов Иван\" я.ogg", "запомнить голос по записи"),
         ("bormo voices --forget \"Иванов Иван\"", "забыть человека")),
        "speakers"),
    "check": Command(
        "проверить звук: фраза через динамики и ваш ответ",
        "Проверка звука вместе с вами: секунда тишины (шум микрофона), фраза через динамики "
        "(слышно ли её в микрофоне - эхо без наушников), затем ваш ответ: распознанный текст и "
        "громкость. В конце - советы.",
        (("bormo check", "проверить звук"),
         ("bormo check --mic гарнитура", "с другим микрофоном")),
        "check"),
    "devices": Command(
        "устройства звука; запомнить свои по умолчанию",
        "Печатает микрофоны и выходы звука и какие из них bormo берёт по умолчанию. С --mic и "
        "--speaker запоминает свои устройства для всех команд.",
        (("bormo devices", "устройства и какие по умолчанию"),
         ("bormo devices --mic гарнитура --speaker наушники", "запомнить свои"),
         ("bormo devices --reset", "забыть: как в системе")),
        "check"),
    "setup": Command(
        "скачать модели заранее",
        "Скачивает модели: без ключей - модель распознавания, детектор речи и голос по умолчанию, "
        "остальное - ключами. Уже скачанное не качается заново. Команды и сами докачивают нужное "
        "при первом запуске, setup - чтобы скачать заранее.",
        (("bormo setup", "основное"),
         ("bormo setup --speakers", "и разметку по говорящим"),
         ("bormo setup --voice xenia", "голос Silero"),
         ("bormo setup --full", "всё, около 1.1 ГБ")),
        "models"),
    "serve": Command(
        "фоновый процесс с моделями",
        "Фоновый процесс держит модели в памяти и открывает микрофон и выход за все команды: ответ "
        "за доли секунды. Его запускает первая команда, которой он нужен (say, chat, live), сам он "
        "выходит после 30 минут простоя.",
        (("bormo serve", "запустить заранее"),
         ("bormo serve --idle 120", "и не выходить 2 часа простоя"),
         ("bormo serve --status", "запущен ли и чем занят"),
         ("bormo serve --stop", "остановить")),
        "say-server"),
    "stop": Command(
        "остановить всё: запись, фоновый процесс, остальные",
        "Останавливает всё: идущую запись (файл закрывается правильно), фоновый процесс и остальные "
        "процессы bormo, кроме MCP-серверов агентов (bormo mcp).",
        (("bormo stop", ""),),
        "say-server"),
    "agents": Command(
        "подключение к агентам: скилл, MCP-сервер, обновление",
        "Показывает, что подключено к агентам: копии скилла в общих каталогах скиллов, MCP-сервер "
        "в настройках агентов, плагин Claude Code, расширения Gemini CLI и Claude Desktop. "
        "--install-skill ставит скилл bormo из пакета, без сети. --install-mcp регистрирует "
        "MCP-сервер bormo в агентах: командой самого агента или правкой его настроек, прежние - в "
        "backups/. --update обновляет подключённое до этой версии, его запускает bormo update.",
        (("bormo agents", "что подключено"),
         ("bormo agents --install-skill", "поставить скилл"),
         ("bormo agents --install-mcp", "MCP во все найденные агенты без скилла"),
         ("bormo agents --install-mcp claude-desktop cursor", "MCP в названные"),
         ("bormo agents --update", "обновить подключённое")),
        "agents"),
    "mcp": Command(
        "MCP-сервер для агентов (stdio)",
        "MCP-сервер для агентов по stdio: инструменты say, listen, transcribe, live и др. Его "
        "запускает агент по своим настройкам, вручную он не нужен.",
        (("claude mcp add bormo -- bormo mcp", "подключить к Claude Code"),),
        "agents-mcp"),
    "update": Command(
        "обновить bormo и подключения к агентам",
        "Ставит последнюю или указанную версию bormo с PyPI и обновляет подключения к агентам: "
        "скилл, плагин Claude Code, расширения. Раз в день bormo сам проверяет, нет ли новой "
        "версии, и пишет об этом строкой.",
        (("bormo update", "последняя версия"),
         ("bormo update 0.12.0", "определённая"),
         ("bormo update --check-period 1w", "проверять новую версию раз в неделю")),
        "versions"),
    "report": Command(
        "отчёт для задачи об ошибке или форма улучшения",
        "Собирает отчёт для задачи об ошибке: версии, устройства, модели, последние ошибки и конец "
        "журнала, без текста фраз, звука и отпечатков голосов. Сам ничего не отправляет: печатает "
        "путь к файлу и ссылку на форму задачи на GitHub. Заголовок и поля формы можно заполнить "
        "ключами: так делает агент, пользователю остаётся проверить и отправить.",
        (("bormo report", "отчёт и ссылка на форму"),
         ("bormo report --open", "и открыть форму в браузере"),
         ("bormo report --idea", "форма улучшения"),
         ('bormo report --open --title="live молчит" --what="..."', "форма, заполненная агентом")),
        "feedback"),
    "help": Command(
        "справка по bormo или по команде",
        "Справка по bormo или по одной команде: то же, что bormo --help и bormo КОМАНДА --help.",
        (("bormo help", "все команды"),
         ("bormo help live", "одна команда")),
        "help"),
    "man": Command(
        "страница руководства bormo(1)",
        "Страница руководства bormo(1): все команды, ключи, переменные окружения и файлы. В Linux "
        "и macOS bormo сам кладёт её рядом со своим каталогом программ и обновляет вместе с собой, "
        "так что работает и man bormo. В Windows - текстом.",
        (("bormo man", "показать"),
         ("bormo man --roff > bormo.1", "исходник страницы")),
        "help"),
}

ENVIRONMENT = (
    ("BORMO_MIC, BORMO_SPEAKER", ("микрофон и выход по умолчанию: часть имени или id из bormo devices; "
                                 "ключи --mic и --speaker важнее")),
    ("BORMO_ASR", "модель распознавания: ru-en (GigaAM v4, по умолчанию) или ru (GigaAM v3)"),
    ("BORMO_MIC_GAIN", "усиление тихого микрофона: auto, system, off - как --mic-gain"),
    ("BORMO_MODELS", "каталог bormo: модели не с Hugging Face, голоса, журналы"),
    ("BORMO_THREADS", "потоки процессора для распознавания, по умолчанию 4"),
    ("BORMO_SERVE_IDLE", "через сколько минут простоя выходит фоновый процесс, по умолчанию 30"),
    ("BORMO_NO_SERVER=1", "без фонового процесса: каждая команда сама загружает модели"),
    ("BORMO_NO_UPDATE_CHECK=1", "не проверять новую версию"),
    ("HF_ENDPOINT", "зеркало Hugging Face, например https://hf-mirror.com"),
)

FILES = (
    ("~/.config/bormotograf/config.json", "настройки: устройства по умолчанию, запись, проверка версии"),
    ("~/.cache/bormotograf/", ("каталог bormo (BORMO_MODELS), в Windows %LOCALAPPDATA%\\bormotograf: "
                              "модели, справочник голосов voices/, журналы server.log и errors.log, "
                              "отчёты reports/")),
    ("~/.cache/huggingface/hub/", "модели с Hugging Face"),
)

GROUP_OF = {name: group for group, names in GROUPS for name in names}
assert set(GROUP_OF) == set(COMMANDS), "команда без группы или группа без команды"

# служебный текст argparse: его строки -> по-русски; чего нет - как есть
RU = {
    "usage: ": "использование: ",
    "positional arguments": "аргументы",
    "options": "ключи",
    "%(heading)s:": "%(heading)s:",
    "show this help message and exit": "показать справку и выйти",
    "show program's version number and exit": "показать версию и выйти",
    "%(prog)s: error: %(message)s\n": "%(prog)s: ошибка: %(message)s\n",
    "%(prog)s: warning: %(message)s\n": "%(prog)s: внимание: %(message)s\n",
    "argument %(argument_name)s: %(message)s": "%(argument_name)s: %(message)s",
    "the following arguments are required: %s": "не хватает аргументов: %s",
    "unrecognized arguments: %s": "неизвестные аргументы: %s",
    "invalid choice: %(value)r (choose from %(choices)s)": "нет такого значения: %(value)r, можно: %(choices)s",
    "invalid choice: %(value)r, maybe you meant %(closest)r? (choose from %(choices)s)":
        "нет такого значения: %(value)r, может быть, %(closest)r? Можно: %(choices)s",
    "invalid %(type)s value: %(value)r": "не то значение: %(value)r",
    "expected one argument": "нужно значение",
    "expected at most one argument": "можно не больше одного значения",
    "expected at least one argument": "нужно хотя бы одно значение",
    "ambiguous option: %(option)s could match %(matches)s": "неоднозначный ключ %(option)s: подходят %(matches)s",
    "not allowed with argument %s": "нельзя вместе с %s",
    "one of the arguments %s is required": "нужен один из ключей %s",
    "ignored explicit argument %r": "лишнее значение %r",
    "can't open '%(filename)s': %(error)s": "не открыть %(filename)s: %(error)s",
}
RU_PLURAL = {"expected %s argument": "нужно значений: %s"}


def russian():
    """Служебный текст argparse - по-русски. Вызывать до создания парсеров: заголовки групп
    ключей переводятся при создании."""
    argparse._ = lambda message: RU.get(message, message)
    argparse.ngettext = lambda one, many, n: RU_PLURAL.get(one, one if n == 1 else many)


class Formatter(argparse.RawDescriptionHelpFormatter):
    """Описание и примеры - как написаны (переносы строк свои), пояснения ключей - по ширине."""

    def __init__(self, prog):
        width = min(shutil.get_terminal_size((WIDTH + 2, 24)).columns - 2, WIDTH)
        super().__init__(prog, max_help_position=30, width=width)


class Parser(argparse.ArgumentParser):
    """Верхний парсер: неизвестная команда - "нет такой команды", а не список всех значений."""

    def error(self, message):
        found = re.match(r"КОМАНДА: нет такого значения: '([^']*)'", message)
        if found:
            message = f"нет такой команды: {found[1]}; команды - bormo help"
        unknown = re.match(r"неизвестные аргументы: (.*)", message)
        if unknown and any(re.match(r"-[\d.,]", arg) for arg in unknown[1].split()):
            # "-1,5%" - текст, а не ключ: argparse такое за текст не примет (#207)
            message += "; текст с минусом в начале - после --: bormo say -- '-1,5%'"
        super().error(message)


def _wrap(text, indent=""):
    return textwrap.fill(text, width=WIDTH, initial_indent=indent, subsequent_indent=indent)


def _examples(examples):
    """Примеры с пояснениями в одну колонку; длинная команда - пояснение сразу после неё."""
    width = max((len(cmd) for cmd, _ in examples if len(cmd) <= EXAMPLE_COLUMN), default=0)
    lines = []
    for cmd, note in examples:
        lines.append(f"  {cmd:<{width}}   # {note}" if note else f"  {cmd}")
    return "\n".join(line.rstrip() for line in lines)


def description(name):
    return _wrap(COMMANDS[name].description)


def epilog(name):
    command = COMMANDS[name]
    return f"примеры:\n{_examples(command.examples)}\n\nподробнее: {DOCS}#{command.anchor}"


def top_description():
    lines = [f"bormo - {SUMMARY}.", "", "команды:"]
    width = max(len(name) for name in COMMANDS)
    for group, names in GROUPS:
        lines.append(f"  {group}")
        for name in names:
            lines.append(f"    {name:<{width}}  {COMMANDS[name].summary}")
    return "\n".join(lines)


def top_epilog():
    lines = ["справка по команде: bormo КОМАНДА --help, всё сразу: bormo man", "", "переменные окружения:"]
    for name, text in ENVIRONMENT:
        lines.append(f"  {name}")
        lines.append(_wrap(text, "      "))
    lines += ["", f"документация: {DOCS}", f"ошибки и пожелания: bormo report, {ISSUES}"]
    return "\n".join(lines)


def subparsers(parser):
    return next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))


def show_help(parser, name=None):
    """bormo help [КОМАНДА]."""
    if name is None:
        parser.print_help()
        return 0
    commands = subparsers(parser).choices
    if name not in commands:
        parser.error(f"нет такой команды: {name}; команды - bormo help")
    commands[name].print_help()
    return 0


# man-страница

def _roff(text):
    """Текст для roff: обратная косая, дефисы ASCII (а не типографские), точка в начале строки."""
    text = text.replace("\\", "\\e").replace("-", "\\-")
    return re.sub(r"^([.'])", r"\\&\1", text, flags=re.M)


def _usage(parser):
    usage = parser.format_usage().strip()
    usage = usage.split(":", 1)[1].strip() if usage.startswith(argparse._("usage: ").strip()) else usage
    return " ".join(usage.split())


def _options(parser):
    lines = []
    for action in parser._actions:
        if action.help == argparse.SUPPRESS or isinstance(action, argparse._HelpAction):
            continue
        if action.option_strings:
            head = ", ".join(f"\\fB{_roff(o)}\\fR" for o in action.option_strings)
            if action.nargs != 0:
                metavar = action.metavar or (("{" + ",".join(action.choices) + "}") if action.choices
                                             else action.dest.upper())
                metavar = " ".join(metavar) if isinstance(metavar, tuple) else metavar
                head += f" \\fI{_roff(metavar)}\\fR"
        else:
            head = f"\\fI{_roff(action.metavar or action.dest)}\\fR"
        lines += [".TP", head, _roff(action.help or "")]
    return lines


def render(parser, version):
    """Страница bormo(1) в roff."""
    commands = subparsers(parser).choices
    out = [f'.\\" bormo {version}: создано bormo man, не править',
           f'.TH BORMO 1 {time.strftime("%Y-%m-%d")} "bormo {_roff(version)}" "Команды пользователя"',
           # без переносов по слогам (ключи, имена моделей) и без растяжки пробелов: HY и AD - для groff,
           # он ставит выравнивание заново в каждом абзаце
           ".nr HY 0", ".nh", ".ds AD l", ".ad l",
           ".SH ИМЯ", f"bormo \\- {_roff(SUMMARY)}",
           ".SH ОБЗОР", ".B bormo", ".I КОМАНДА", "[\\fIключи\\fR]",
           ".SH ОПИСАНИЕ",
           _roff("Бормотограф распознаёт и синтезирует русскую речь на этом компьютере: голосовой "
                 "разговор с агентом, расшифровка звонков по ходу и по записи с разметкой по говорящим, "
                 "озвучка текста. Звук и текст никуда не отправляются, модели скачиваются при первом "
                 "запуске."),
           ".PP", _roff("Команды по группам:")]
    for group, names in GROUPS:
        out += [".TP", _roff(group), _roff(", ".join(names))]
    out.append(".SH КОМАНДЫ")
    for group, names in GROUPS:
        for name in names:
            command, sub = COMMANDS[name], commands[name]
            usage = _usage(sub).removeprefix(f"bormo {name}")
            out += [f".SS {name}", _roff(command.summary), ".PP", f"\\fBbormo {name}\\fR{_roff(usage)}",
                    ".PP", _roff(command.description)]
            out += _options(sub)
            out += [".PP", "Примеры:", ".RS", ".nf"]
            out += [_roff(line.strip()) for line in _examples(command.examples).splitlines()]
            out += [".fi", ".RE", ".PP", _roff(f"Подробнее: {DOCS}#{command.anchor}")]
    out.append(".SH ОКРУЖЕНИЕ")
    for name, text in ENVIRONMENT:
        out += [".TP", f"\\fB{_roff(name)}\\fR", _roff(text)]
    out.append(".SH ФАЙЛЫ")
    for name, text in FILES:
        out += [".TP", f"\\fI{_roff(name)}\\fR", _roff(text)]
    out += [".SH ОШИБКИ", _roff(f"Сообщить об ошибке или предложить улучшение: bormo report, {ISSUES}"),
            ".SH СМОТРИТЕ ТАКЖЕ", _roff(f"Документация: {DOCS}")]
    return "\n".join(out) + "\n"


def plain(parser):
    """Вся справка текстом: man-страница там, где man нет (Windows)."""
    parts = [parser.format_help()]
    commands = subparsers(parser).choices
    for _group, names in GROUPS:
        for name in names:
            parts += ["\n\n", commands[name].format_help()]
    return "".join(parts)


def man_path():
    """Куда класть bormo.1: share/man/man1 рядом с каталогом программ, откуда запущен bormo, или None
    (Windows; запуск не программой bormo - python -m; программы по этому пути нет - тесты с
    sys.argv = ["bormo", ...]: иначе страница легла бы на два каталога выше текущего)."""
    if sys.platform == "win32":
        return None
    program = Path(sys.argv[0]) if sys.argv and sys.argv[0] else None
    if program is None or program.name != "bormo" or not program.is_file():
        return None
    return Path(os.path.abspath(program)).parent.parent / "share" / "man" / "man1" / "bormo.1"


def installed_version_text(page):
    """Версия bormo, создавшего страницу (первая строка), или None."""
    found = re.match(r'^\.\\" bormo (\S+):', page)
    return found[1] if found else None


def installed_version(path):
    try:
        with open(path, encoding="utf-8") as f:
            return installed_version_text(f.readline())
    except (OSError, UnicodeDecodeError):
        return None


def install(parser, version, path=None):
    """Положить или обновить bormo.1: путь или None, если класть некуда."""
    path = path or man_path()
    if path is None:
        return None
    if installed_version(path) == version:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"bormo.1.{os.getpid()}.tmp")
    tmp.write_text(render(parser, version), encoding="utf-8")
    os.replace(tmp, path)
    return path


def refresh(parser, version):
    """Любая команда: положить или обновить страницу молча; не вышло - не мешать команде."""
    try:
        install(parser, version)
    except OSError:
        pass


def show_man(parser, version, roff=False):
    """bormo man: страница через man, --roff - исходник, без man (Windows) - текст."""
    if roff:
        sys.stdout.write(render(parser, version))
        return 0
    viewer = shutil.which("man") if sys.platform != "win32" else None
    if viewer is None or not sys.stdout.isatty():
        sys.stdout.write(plain(parser) if viewer is None else render(parser, version))
        return 0
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "bormo.1"
        page.write_text(render(parser, version), encoding="utf-8")
        return subprocess.run([viewer, str(page)], check=False).returncode
