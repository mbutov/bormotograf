"""Обратная связь: `bormo report` и журнал ошибок errors.log (#166).

Ошибка команды, которую bormo не ждал (не сообщение SystemExit), пишется в
errors.log в каталоге bormotograf: время, версия, система, команда без текста
и трассировка, последние ERRORS_KEEP. В терминале - куда записана и как
сообщить.

`bormo report` собирает отчёт для задачи в один файл Markdown: версии,
модели, фоновый процесс, устройства, переменные окружения (только нужные для
разбора ошибок, без ключей), последние ошибки и конец журнала фонового
процесса. Сам ничего не отправляет: --open открывает форму задачи на GitHub,
файл прикладывает пользователь. --idea - форма улучшения, без отчёта.
Заголовок и поля формы (--title, --what, --steps; для улучшения --goal, --now,
--proposal) агент заполняет за пользователя: они уходят в адрес формы, и
пользователю остаётся проверить текст и отправить задачу (#227).

В отчёт не попадают текст фраз и ответов, звук, расшифровки, отпечатки
голосов и ключ фонового процесса; домашний каталог - "~", машины --ssh и
адреса user@host - "<host>", имя пользователя - "<user>".
"""

import contextlib
import getpass
import io
import json
import os
import platform
import re
import sys
import threading
import time
import traceback
import urllib.parse
from datetime import datetime
from pathlib import Path

from ..core import models

REPO = "https://github.com/mbutov/bormotograf"
ERRORS_KEEP = 20  # столько последних ошибок хранить в errors.log
LOG_LINES = 200  # столько последних строк журнала фонового процесса - в отчёт
DEVICES_WAIT_S = 15  # список устройств: дольше не ждать (зависший звуковой сервер)
URL_MAX = 8000  # адрес формы задачи с полями: длиннее браузеры и GitHub не примут
TRIM_MARK = "\n..."
# ключ bormo report -> (id поля формы в .github/ISSUE_TEMPLATE, подпись поля); порядок - по важности
BUG_FIELDS = {"what": ("what", "Что случилось"), "steps": ("steps", "Как повторить")}
IDEA_FIELDS = {"goal": ("goal", "Что хотите сделать"), "now": ("now", "Как это делается сейчас и что мешает"),
               "proposal": ("idea", "Как могло бы быть")}
# значения этих ключей - в журнал ошибок как есть, остальных - "<...>" (имена, пути, машины)
SAFE_OPTIONS = {"--asr", "--engine", "--speed", "--mic-gain", "--num-speakers", "--idle", "--examples",
                "--check-period"}
# строки журнала фонового процесса с текстом фраз (отладка BORMO_DEBUG): после метки - текст
TEXT_MARKERS = ("отброшена: ", "подписчикам: ")
# переменные, которые bormo читает и которые помогают разобрать ошибку: в отчёт - со значением.
# Пути потом проходят redact (домашний каталог, имя пользователя), из адреса зеркала HF убираются
# имя и пароль; имена устройств (BORMO_MIC, BORMO_SPEAKER) и так есть в разделе "Устройства".
ENV_SHOWN = ("BORMO_ASR", "BORMO_MIC", "BORMO_SPEAKER", "BORMO_MIC_GAIN", "BORMO_THREADS", "BORMO_SERVE_IDLE",
             "BORMO_NO_SERVER", "BORMO_NO_UPDATE_CHECK", "BORMO_DEBUG", "BORMO_MODELS", "BORMO_NATIVE",
             "BORMO_NATIVE_APP", "HF_HUB_OFFLINE", "HF_ENDPOINT", "HF_HOME", "HF_HUB_CACHE")
# служебные переменные фонового процесса (BORMO_SUPERVISOR - порт и ключ сторожа) и тестов:
# в отчёт не попадают даже именем
ENV_HIDDEN = ("BORMO_SUPERVISOR", "BORMO_WORKER_ID", "BORMO_TEST_")
# прочие BORMO_* с такими словами в имени - тоже не попадают: похожи на ключи
SECRET_WORDS = ("TOKEN", "KEY", "SECRET", "PASS", "AUTH", "CRED")


def errors_path():
    return models.home() / "errors.log"


def _platform():
    return f"{platform.system()} {platform.release()} {platform.machine()}, Python {platform.python_version()}"


def _version():
    from .. import installed_version

    return installed_version()


def command_line(argv):
    """Команда без текста и личного: `bormo say <текст> --voice dmitri`, файлы - "<файл .mp3>"."""
    if not argv:
        return "bormo"
    words, i = ["bormo"], 0
    args = list(argv)
    command = args[0] if args and not args[0].startswith("-") else None
    while i < len(args):
        word = args[i]
        if i == 0 and command:
            words.append(word)
        elif word.startswith("-"):
            name, eq, value = word.partition("=")
            words.append(name if not eq else f"{name}={value if name in SAFE_OPTIONS else '<...>'}")
            takes = not eq and i + 1 < len(args) and not args[i + 1].startswith("-")
            if takes and _has_value(command, name):
                i += 1
                words.append(args[i] if name in SAFE_OPTIONS else "<...>")
        elif command == "say":
            words.append("<текст>")
        else:
            suffix = Path(word).suffix
            words.append(f"<файл {suffix}>" if suffix else "<...>")
        i += 1
    return " ".join(words)


def _has_value(command, option):
    """У ключа есть значение (а не флаг): по разбору командной строки самого bormo."""
    flags = {"--plain", "--speakers", "--full", "--silero", "--stop", "--status", "--foreground", "--setup",
             "--interrupt", "--speech-events", "--raw-mic", "--typing", "--mute-mic", "-n", "--dry-run",
             "--open", "--idea", "-h", "--help", "-V", "--version"}
    return option not in flags


def record_error(argv, exc=None):
    """Записать непойманную ошибку в errors.log; путь или None (записать не удалось - не мешать выходу)."""
    try:
        text = "".join(traceback.format_exception(exc)) if exc else traceback.format_exc()
        entry = {"time": datetime.now().isoformat(timespec="seconds"), "version": _version(),
                 "platform": _platform(), "command": command_line(argv), "traceback": redact(text)}
        path = errors_path()
        entries = _errors()[-(ERRORS_KEEP - 1):] + [entry]
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries), encoding="utf-8")
        os.replace(tmp, path)
        return path
    except Exception:  # noqa: BLE001 - журнал ошибок не должен сам ронять команду
        return None


def _errors():
    try:
        lines = errors_path().read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    found = []
    for line in lines:
        with contextlib.suppress(ValueError):
            found.append(json.loads(line))
    return found


def redact(text):
    """Убрать личное: домашний каталог, имя пользователя, машины, текст фраз."""
    home = str(Path.home())
    for variant in {home, home.replace("\\", "/"), home.replace("/", "\\")}:
        if len(variant) > 1:
            text = text.replace(variant, "~")
    text = re.sub(r"\b([a-zA-Z][\w+.-]*://)[^\s/@<>]+@[\w.-]+", r"\1<...>@<host>", text)  # имя и пароль в адресе
    text = re.sub(r"\b[\w.-]+@[\w.-]+\b", "<host>", text)
    text = re.sub(r"(# ssh )[^\s:]+:", r"\1<host>:", text)
    with contextlib.suppress(Exception):
        user = getpass.getuser()
        if len(user) > 2:
            text = re.sub(rf"(?<![\w]){re.escape(user)}(?![\w])", "<user>", text)
    lines = []
    for line in text.splitlines():
        for marker in TEXT_MARKERS:
            if marker in line:
                line = line[:line.index(marker) + len(marker)] + "<текст>"
        lines.append(line)
    return "\n".join(lines) + ("\n" if text.endswith("\n") else "")


def _captured(func, wait_s=DEVICES_WAIT_S):
    """Вывод func() (stdout и stderr) или причина, почему его нет; дольше wait_s не ждать."""
    out = io.StringIO()
    result = {}

    def run():
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                func()
        except BaseException as e:  # noqa: BLE001 - в отчёт и сбой: он сам по себе важен
            result["error"] = f"{type(e).__name__}: {e}"

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(wait_s)
    if thread.is_alive():
        return f"не ответило за {wait_s} с\n{out.getvalue()}"
    return out.getvalue() + (f"ошибка: {result['error']}\n" if "error" in result else "")


def _size(path):
    """Размер файлов каталога в байтах; ссылки кэша HF - по файлам, на которые указывают."""
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            with contextlib.suppress(OSError):
                total += os.stat(os.path.join(root, name)).st_size
    return total


def _models():
    """Модели bormo в кэше HF и содержимое каталога bormotograf; чужие модели кэша не показываются."""
    known = [(f"распознавание {name}", model) for name, model in models.ASR.items()]
    known += [(f"голос {name}", entry[0]) for name, entry in models.VOICES.items()]
    known += [("словарь espeak", models.ESPEAK), ("отпечатки голосов", models.EMBEDDING)]
    lines = []
    for label, model in known:
        try:
            path = models._cached(model)
        except Exception as e:  # noqa: BLE001 - отчёт собирается и при сломанном кэше
            lines.append(f"* {label}: ошибка проверки {type(e).__name__}: {e}")
            continue
        lines.append(f"* {label}: {'есть' if path else 'нет'} в кэше HF")
    with contextlib.suppress(OSError):
        for entry in sorted(models.home().iterdir()):
            if entry.name in ("voices", "said", "server.json"):  # биометрия, отметки записей, ключ
                lines.append(f"* {entry.name}{'/' if entry.is_dir() else ''} в каталоге bormotograf (не показывается)")
                continue
            size = _size(entry) if entry.is_dir() else entry.stat().st_size
            lines.append(f"* {entry.name}{'/' if entry.is_dir() else ''} в каталоге bormotograf: {size / 1e6:.1f} МБ")
    return "\n".join(lines) or "нет"


def _packages():
    from importlib.metadata import PackageNotFoundError
    from importlib.metadata import version as installed

    found = []
    for name in ("bormotograf-native", "sherpa-onnx", "av", "soundcard", "livekit", "huggingface-hub", "torch"):
        try:
            found.append(f"{name} {installed(name)}")
        except PackageNotFoundError:
            pass
    return ", ".join(found)


def _install():
    exe = Path(sys.executable).as_posix()
    if "/uv/tools/" in exe:
        return "uv tool"
    if "/.venv/" in exe or os.environ.get("VIRTUAL_ENV"):
        return "окружение разработки"
    return "другая"


def _log_tail():
    from ..client.server import log_path

    try:
        with open(log_path(), "rb") as log:
            log.seek(0, os.SEEK_END)
            log.seek(max(log.tell() - (256 << 10), 0))
            lines = log.read().decode("utf-8", "replace").splitlines()[-LOG_LINES:]
    except OSError:
        return "журнала нет"
    return "\n".join(lines)


def build():
    """Текст отчёта (Markdown), уже без личного."""
    from ..client import server

    errors = _errors()
    parts = [
        "# Отчёт bormo",
        "",
        f"Собран {datetime.now():%Y-%m-%d %H:%M}.",
        "Без текста фраз, звука, расшифровок и отпечатков голосов.",
        "Перед отправкой просмотрите: имена устройств бывают личными, их можно заменить.",
        "",
        "## Версии",
        "",
        f"* bormotograf {_version()}",
        f"* {_platform()}",
        f"* установка: {_install()}",
        f"* пакеты: {_packages()}",
        "",
        "## Фоновый процесс",
        "",
        "```",
        _captured(server.status, 10).strip(),
        "```",
        "",
        "## Устройства",
        "",
        "```",
        _captured(_devices).strip(),
        "```",
        "",
        "## Подключения к агентам",
        "",
        _captured(_agents, 60).strip(),
        "",
        "## Модели",
        "",
        _models(),
        "",
        "## Переменные",
        "",
        _environment(),
        "",
        f"## Последние ошибки ({len(errors)})",
        "",
    ]
    if not errors:
        parts.append("нет")
    for entry in errors[-5:]:
        parts += [f"### {entry.get('time')}: {entry.get('command')}", "",
                  f"bormotograf {entry.get('version')}, {entry.get('platform')}", "", "```",
                  str(entry.get("traceback", "")).rstrip(), "```", ""]
    parts += ["", f"## Журнал фонового процесса (последние {LOG_LINES} строк)", "", "```", _log_tail(), "```", ""]
    return redact("\n".join(parts))


def _environment():
    """Раздел "Переменные": разрешённые - со значением, прочие BORMO_* - только именем."""
    lines = []
    for name, value in sorted(os.environ.items()):
        if name in ENV_SHOWN:
            lines.append(f"* {name}={_without_userinfo(value) if name == 'HF_ENDPOINT' else value}")
        elif (name.startswith("BORMO_") and not name.startswith(ENV_HIDDEN)
              and not any(word in name for word in SECRET_WORDS)):
            lines.append(f"* {name} задана (значение не показывается)")
    return "\n".join(lines) or "нет"


def _without_userinfo(url):
    """Адрес без имени и пароля (https://user:pass@host -> https://<...>@host): хост зеркала нужен для разбора."""
    return re.sub(r"^([a-zA-Z][\w+.-]*://)?[^\s/@]+@", r"\1<...>@", url)


def _agents():
    from .agents import status

    print("\n".join(status()))


def _devices():
    from ..system.audio import list_devices

    list_devices()


def issue_url(kind="bug", fields=None):
    """kind - bug или enhancement, имя формы в .github/ISSUE_TEMPLATE.

    Форма новой задачи на GitHub с заполненными полями и список полей, обрезанных под длину адреса.

    fields - id поля формы (title, what, steps, environment; goal, now, idea) -> текст, по порядку
    важности: что не помещается в URL_MAX, обрезается, начиная с последних.
    """
    url = f"{REPO}/issues/new?" + urllib.parse.urlencode({"template": f"{kind}.yml"})
    cut = []
    for name, text in (fields or {}).items():
        room = URL_MAX - len(url) - len(f"&{name}=")
        fitted = _fit(text, room)
        if fitted != text:
            cut.append(name)
        if fitted:
            url += "&" + urllib.parse.urlencode({name: fitted})
    return url, cut


def _fit(text, room):
    """Текст, который в кодировке адреса занимает не больше room знаков; обрезанный - с отметкой."""
    if len(_quoted(text)) <= room:
        return text
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if len(_quoted(text[:middle] + TRIM_MARK)) <= room:
            low = middle
        else:
            high = middle - 1
    return text[:low] + TRIM_MARK if low else ""


def _quoted(text):
    return urllib.parse.quote_plus(text)


def _summary():
    errors = _errors()
    lines = [f"bormotograf {_version()}, {_platform()}, установка: {_install()}"]
    if errors:
        last = errors[-1]
        tail = str(last.get("traceback", "")).strip().splitlines()[-1:] or [""]
        lines.append(f"последняя ошибка {last.get('time')}: {last.get('command')} - {tail[0]}")
    return redact("\n".join(lines))


def run(out=None, open_form=False, idea=False, title="", form=None):
    """bormo report: файл отчёта, путь и что дальше; --idea - только форма улучшения.

    title и form (id поля формы -> текст) подставляются в форму задачи.
    """
    fields = {"title": title, **(form or {})}
    if idea:
        url, cut = issue_url("enhancement", _filled(fields))
        print(f"улучшение - форма задачи: {url}")
        if not form:
            print("опишите, что хотите сделать, как это делается сейчас и что мешает")
        _warn_cut(cut)
        _open(url, open_form)
        return 0
    text = build()
    path = Path(out) if out else models.home() / "reports" / f"report-{time.strftime('%Y%m%d-%H%M%S')}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    url, cut = issue_url("bug", _filled({**fields, "environment": _summary()}))
    print(f"отчёт: {path}")
    print("просмотрите его: текста фраз, звука и расшифровок там нет, но имена устройств бывают личными")
    print(f"ошибка - форма задачи (приложите файл отчёта): {url}")
    _warn_cut(cut)
    _open(url, open_form)
    return 0


def _filled(fields):
    return {name: text for name, text in fields.items() if text}


def _warn_cut(cut):
    if cut:
        print(f"не поместилось в адрес формы, обрезано: {', '.join(cut)} - допишите в форме", file=sys.stderr)


def _open(url, open_form):
    if not open_form:
        return
    import webbrowser

    if not webbrowser.open(url):
        print("браузер не открылся: откройте ссылку выше сами", file=sys.stderr)
