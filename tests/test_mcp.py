"""MCP-сервер `bormo mcp` на подменной bormo: протокол, аргументы, процессы инструментов.

Сервер - настоящий, по stdio; команды он запускает модулем bormotograf.cli, и вместо него здесь -
подменённый: печатает заготовленное и записывает, что его запускали.
"""

import ast
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import commandline

from bormotograf.core import helper

ROOT = Path(__file__).resolve().parent.parent
PROTOCOL = "2025-11-25"  # новейший с initialize
PREVIEW_CHARS = 4000  # столько знаков расшифровки в ответе (files.rs)

FAKE = r'''
import os, sys, time
args = sys.argv[1:]
cmd = args[0]
with open(os.path.join(os.path.dirname(__file__), "started.txt"), "a", encoding="utf-8") as f:
    f.write(f"{cmd} {os.getpid()}\n")
if cmd == "say":  # что пришло: в файл рядом (stderr сервер отбрасывает)
    with open("say.txt", "w", encoding="utf-8") as f:
        f.write(repr([args, sys.stdin.read()]))
elif cmd == "chat" and "--mic=пауза" in args:  # реплика с паузой посреди: строка первой фразы, речь идёт дальше
    print("# слушаю: тест", file=sys.stderr, flush=True)
    print("# речь", file=sys.stderr, flush=True)
    print("# тишина", file=sys.stderr, flush=True)
    print("[10:00:00] сначала сделай сборку", flush=True)
    time.sleep(0.3)
    print("# речь", file=sys.stderr, flush=True)
    time.sleep(2.5)  # говорит дольше pause, строки пока нет
    print("# тишина", file=sys.stderr, flush=True)
    time.sleep(0.3)
    print("[10:00:03] а потом прогони тесты", flush=True)
    time.sleep(60)
elif cmd == "chat" and "--mic=тихо" in args:  # пользователь молчит
    print("# слушаю: тест", file=sys.stderr, flush=True)
    time.sleep(60)
elif cmd == "chat":
    print("# слушаю: тест", file=sys.stderr, flush=True)
    time.sleep(0.2)
    print("[10:00:00] привет", flush=True)
    time.sleep(0.4)
    print("[10:00:01] как дела", flush=True)
    time.sleep(60)
elif cmd == "live":
    if "--me=медленно" in args:
        time.sleep(60)
    if "--mic=нет такого" in args:
        print("микрофон не найден", file=sys.stderr)
        sys.exit(1)
    print("# Hugging Face недоступен: нет сети", file=sys.stderr, flush=True)
    print("# фоновый процесс не запустился", file=sys.stderr, flush=True)
    time.sleep(0.5)
    named = dict(arg[2:].split("=") for arg in args if arg.startswith("--"))
    me, them = named.get("me", "я"), named.get("them", "собеседник")
    print(f"# {them}: выход", file=sys.stderr, flush=True)
    print(f"# {me}: микрофон", file=sys.stderr, flush=True)
    print("[10:00:00 собеседник] здравствуйте", flush=True)
    time.sleep(60)
elif cmd == "transcribe":
    if any("плохой" in a for a in args):
        print("# начало", file=sys.stderr)
        print("не удалось прочитать файл", file=sys.stderr)
        sys.exit(2)
    if any("длинный" in a for a in args):
        for i in range(500):
            print(f"[00:{i // 60:02d}:{i % 60:02d}] Анна: фраза {i}")
        sys.exit(0)
    print("[00:00:01] " + " ".join(args[1:]))
elif cmd == "report":
    print(repr(args[1:]))
elif cmd == "devices" and "--mic=зависло" in args:
    time.sleep(60)
elif cmd == "voices" and os.environ.get("FAKE_VOICES") == "сбой":
    print("ошибка bormo записана в errors.log; сообщить разработчику - bormo report", file=sys.stderr)
    sys.exit(101)
else:
    print(cmd)
'''


class Client:
    """Клиент MCP: запущенный `bormo mcp` и его ответы."""

    def __init__(self, folder, **env):
        package = Path(folder, "modules", "bormotograf")
        package.mkdir(parents=True)
        (package / "__init__.py").touch()
        (package / "cli.py").write_text(FAKE, encoding="utf-8")
        self.log = package / "started.txt"
        self.messages = []
        self.cond = threading.Condition()
        self.next_id = 0
        env = commandline.environment(folder, {"PYTHONPATH": str(package.parent), "PYTHONUTF8": "1", **env})
        self.process = subprocess.Popen(["bormo", "mcp"], executable=str(helper.required()), cwd=folder, env=env,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        for line in self.process.stdout:
            with self.cond:
                self.messages.append(json.loads(line))
                self.cond.notify_all()

    def close(self):
        """Закрыть stdin и дождаться выхода: код."""
        self.process.stdin.close()
        return self.ended()

    def ended(self, timeout=45):
        code = self.process.wait(timeout)
        self.reader.join(5)
        self.process.stdout.close()
        return code

    def write(self, line):
        self.process.stdin.write(line + "\n")
        self.process.stdin.flush()

    def send(self, method, params=None, id_=True):
        message = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if id_:
            self.next_id += 1
            message["id"] = self.next_id
        self.write(json.dumps(message, ensure_ascii=False))
        return message.get("id")

    def find(self, matches, timeout=10):
        """Первое сообщение сервера, для которого matches истинно, или None."""
        with self.cond:
            self.cond.wait_for(lambda: any(map(matches, self.messages)), timeout)
            return next(filter(matches, self.messages), None)

    def answer(self, id_, timeout=10):
        return self.find(lambda message: message.get("id") == id_, timeout)

    def started(self, command):
        """Номера процессов, которыми запускали команду bormo."""
        lines = self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []
        return [int(line.split()[1]) for line in lines if line.split()[0] == command]


@unittest.skipUnless(helper.path(), "нет помощника bormotograf")
class McpCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name).resolve()  # macOS: /var - ссылка на /private/var
        self.client = Client(self.tmp, **self.environment())
        self.addCleanup(self.stop)
        self.start()

    def environment(self):
        """Свои переменные окружения сервера."""
        return {}

    def start(self):
        self.greeting = self.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                                    "clientInfo": {"name": "t", "version": "1"}})["result"]
        self.client.send("notifications/initialized", id_=False)

    def stop(self):
        if self.client.process.poll() is None:
            self.client.close()

    def request(self, method, params=None, timeout=10):
        answer = self.client.answer(self.client.send(method, params), timeout)
        self.assertIsNotNone(answer, f"{method}: нет ответа")
        return answer

    def call(self, name, **arguments):
        """Начать вызов инструмента: id запроса."""
        return self.client.send("tools/call", {"name": name, "arguments": arguments})

    def result(self, id_, timeout=10):
        """(текст, ошибка ли это) начатого вызова."""
        answer = self.client.answer(id_, timeout)
        self.assertIsNotNone(answer, "нет ответа")
        return answer["result"]["content"][0]["text"], answer["result"]["isError"]

    def tool(self, name, **arguments):
        return self.result(self.call(name, **arguments), 45)

    def ok(self, name, **arguments):
        text, is_error = self.tool(name, **arguments)
        self.assertFalse(is_error, text)
        return text

    def refused(self, name, **arguments):
        text, is_error = self.tool(name, **arguments)
        self.assertTrue(is_error, (name, arguments, text))
        return text

    def until(self, is_done, what):
        deadline = time.monotonic() + 10
        while not is_done():
            self.assertLess(time.monotonic(), deadline, what)
            time.sleep(0.02)

    def process_of(self, command):
        """Номер процесса запущенной команды: дождаться запуска."""
        self.until(lambda: self.client.started(command), f"{command} не запущен")
        return self.client.started(command)[-1]

    def assert_gone(self, pid):
        self.until(lambda: not is_running(pid), "процесс инструмента остался работать")

    def sound(self, name="звонок.m4a"):
        path = self.tmp / name
        path.write_bytes(b"")
        return path


def is_running(pid):
    if sys.platform == "win32":
        found = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, check=False)
        return str(pid).encode() in found.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class ProtocolTest(McpCase):
    def test_initialize_negotiates_version(self):
        self.assertEqual(self.greeting["protocolVersion"], "2025-06-18")
        self.assertEqual(self.greeting["serverInfo"]["name"], "bormotograf")
        self.assertEqual(self.greeting["serverInfo"]["version"], commandline.VERSION)
        self.assertIn("tools", self.greeting["capabilities"])
        self.assertIn("stop_listening - закрыть", self.greeting["instructions"])

    def test_errors(self):
        self.assertEqual(self.request("ping")["result"], {})
        self.assertEqual(self.request("resources/read", {"uri": "x:"})["error"]["code"], -32601)
        self.assertEqual(self.request("tools/call", {"name": "нет"})["error"]["code"], -32602)
        self.assertEqual(self.request("tools/call", {"arguments": {}})["error"]["code"], -32602)

    def test_malformed_messages_do_not_break_connection(self):
        for line in ("{не json", "[]", '{"jsonrpc": "2.0", "id": [1], "method": "ping"}',
                     '{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": [1]}',
                     '{"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": [1]}}',
                     '{"jsonrpc": "2.0", "method": "notifications/cancelled", "params": [1]}'):
            self.client.write(line)
        self.assertEqual(self.ok("devices"), "devices")
        self.assertIsNotNone(self.client.find(lambda message: message.get("error", {}).get("code") == -32600))

    def test_progress(self):
        """Клиент с progressToken узнаёт, что вызов идёт: по этим сообщениям он продлевает ожидание."""
        self.client.send("tools/call", {"name": "listen", "arguments": {"timeout": 0.3, "mic": "тихо"},
                                        "_meta": {"progressToken": "т1"}})
        found = self.client.find(lambda message: message.get("method") == "notifications/progress")
        self.assertEqual(found["params"], {"progressToken": "т1", "progress": 1.0, "message": "слушаю"})

    def test_cancelled_call_gets_no_answer(self):
        """Отменённый вызов кончается сразу, ответа на него нет (#163)."""
        id_ = self.call("devices", mic="зависло")
        pid = self.process_of("devices")
        self.client.send("notifications/cancelled", {"requestId": id_}, id_=False)
        self.assert_gone(pid)
        started = time.monotonic()
        self.assertEqual(self.client.close(), 0)
        self.assertLess(time.monotonic() - started, 5)  # закрытый stdin его и не ждёт
        self.assertIsNone(self.client.answer(id_, timeout=0))

    def test_stdin_closed_answers_started_calls(self):
        """Клиент закрыл stdin сразу после запроса: короткий вызов доделан и отвечен (#245)."""
        id_ = self.call("voices")
        self.assertEqual(self.client.close(), 0)
        self.assertEqual(self.result(id_, timeout=0), ("voices", False))

    def test_stdin_closed_aborts_listen_at_once(self):
        """listen после закрытия stdin микрофон не держит, но и он получает ответ (#245)."""
        id_ = self.call("listen", timeout=60, pause=60)
        pid = self.process_of("chat")
        started = time.monotonic()
        self.assertEqual(self.client.close(), 0)
        self.assertLess(time.monotonic() - started, 8)
        text, is_error = self.result(id_, timeout=0)
        self.assertTrue(is_error)
        self.assertIn("listen прерван: клиент закрыл stdin", text)
        self.assert_gone(pid)

    @unittest.skipIf(sys.platform == "win32", "в Windows клиент снимает сервер, а не просит закончить")
    def test_terminated_server_closes_microphone(self):
        self.ok("listen", timeout=5, pause=0.1)
        pid = self.process_of("chat")
        self.client.process.send_signal(signal.SIGTERM)
        self.assertEqual(self.client.ended(), 0)
        self.assert_gone(pid)


class WithoutInitializeTest(McpCase):
    def start(self):
        pass

    def test_unknown_version_and_early_request(self):
        self.assertIn("error", self.request("tools/list"))  # до initialize - отказ, связь остаётся
        answer = self.request("initialize", {"protocolVersion": "2099-01-01", "capabilities": {},
                                             "clientInfo": {"name": "t", "version": "1"}})
        self.assertEqual(answer["result"]["protocolVersion"], PROTOCOL)

    def test_closed_without_requests(self):
        self.assertEqual(self.client.close(), 0)
        self.assertEqual(self.client.messages, [])


class ToolsTest(McpCase):
    def test_arguments_checked(self):
        for name, given, reason in (("say", {}, "не задан text"), ("say", {"text": "да", "speed": "быстро"}, "speed"),
                                    ("say", {"text": "да", "engine": "espeak"}, "piper, silero"),
                                    ("listen", {"lounder": True}, "нет параметра lounder"),
                                    ("transcribe", {"files": ["a"], "num_speakers": 2.5}, "нужен integer")):
            self.assertIn(reason, self.refused(name, **given))

    def test_null_and_whole_float_arguments(self):
        """Необязательный параметр явным null - как не заданный, 2.0 для целого - целое."""
        self.ok("say", text="да", voice=None, out=None)
        text = self.ok("transcribe", files=[str(self.sound())], num_speakers=2.0, out=None)
        self.assertIn("--num-speakers=2", text.split())

    def test_say_rejects_empty_text_and_bad_speed(self):
        """Пустой текст и скорость 0 не звучат: ошибка, а не "сказано" (#145)."""
        self.refused("say", text="  \n")
        self.refused("say", text="\U0001f680 ***")
        self.refused("say", text="да", speed=0)
        self.assertEqual(self.client.started("say"), [])

    def test_say_text_via_stdin(self):
        """Текст - через stdin, а не аргументом: начало с "-" не примут за ключ (#163)."""
        self.assertEqual(self.ok("say", text="-v это не ключ", voice="denis", seen="10:20:30"), "сказано")
        args, stdin = ast.literal_eval((self.tmp / "say.txt").read_text(encoding="utf-8"))
        self.assertEqual(stdin, "-v это не ключ")
        self.assertEqual(args, ["say", "--speed=1", "--voice=denis", "--seen=10:20:30"])

    def test_report_fields_as_single_arguments(self):
        """Поля формы - ключом с "=": текст с "-" в начале не примут за ключ (#227)."""
        text = self.ok("report", title="-v сломался", what="", open=True)
        self.assertEqual(ast.literal_eval(text), ["--open", "--title=-v сломался"])

    def test_name_only_for_transcripts(self):
        """name правит файл на месте: чужой текстовый файл - ошибка, файл не тронут (#138)."""
        config = self.tmp / "config.yaml"
        config.write_text("name: prod\ncurrent-context: prod\n", encoding="utf-8")
        notes = self.tmp / "заметки.txt"
        notes.write_text("current-context: prod\n", encoding="utf-8")
        for path in (config, notes, self.tmp / "нет.txt"):
            self.refused("name", transcript=str(path), names={"current-context": "evil"})
        self.assertEqual(self.client.started("name"), [])
        transcript = self.tmp / "звонок.txt"
        transcript.write_text("[00:00:01] Говорящий 1: привет\n\n[00:00:03] Говорящий 2: да\n", encoding="utf-8")
        self.ok("name", transcript=str(transcript), names={"Говорящий 1": "Анна"})

    def test_prints_of_same_named_record_do_not_count(self):
        """Отпечатки расшифровки calls/meeting.md не делают расшифровкой project/meeting.md."""
        records = self.tmp / "models" / "voices" / "records"
        records.mkdir(parents=True)
        paths = [self.tmp / folder / "meeting.md" for folder in ("calls", "project")]
        for path in paths:
            path.parent.mkdir()
            path.write_text("без отметок времени\n", encoding="utf-8")
        digest = hashlib.sha1(str(paths[0]).encode()).hexdigest()[:8]
        (records / f"meeting-{digest}.json").write_text("{}", encoding="utf-8")
        self.ok("name", transcript=str(paths[0]), names={"а": "б"})
        self.assertIn("не расшифровка bormo", self.refused("name", transcript=str(paths[1]), names={"а": "б"}))

    def test_transcribe(self):
        audio, text = self.sound(), self.sound().with_suffix(".txt")
        self.assertEqual(self.ok("transcribe", files=[str(audio)]), f"[00:00:01] {audio}")
        found = self.ok("transcribe", files=[str(audio)], speakers=True)
        self.assertIn(f"--speakers -o {text}", found)
        self.assertIn(f"# сохранено в {text}", found)
        self.assertIn("нет файла", self.refused("transcribe", files=[str(self.tmp / "нет.mp3")]))
        bad = self.sound("плохой.mp3")
        self.assertIn("не удалось прочитать файл", self.refused("transcribe", files=[str(bad)]))

    def test_long_transcript_preview(self):
        """Часовой созвон в файл: в ответе путь, число строк и начало, а не всё (#71)."""
        audio = self.sound("длинный.m4a")
        text = self.ok("transcribe", files=[str(audio)], speakers=True)
        self.assertIn(f"# сохранено в {audio.with_suffix('.txt')}: строк - 500, ниже первые 40", text)
        self.assertIn("фраза 39\n...", text)
        self.assertNotIn("фраза 40", text)
        self.assertLess(len(text), PREVIEW_CHARS + 500)

    def test_files_not_overwritten(self):
        """Агент просит записать файл: только расширения звука или текста и только новый файл (#46)."""
        audio, existing = self.sound(), self.tmp / "заметки.txt"
        existing.write_text("важное", encoding="utf-8")
        for name, given in (("say", {"text": "да", "out": str(existing)}),
                            ("say", {"text": "да", "out": str(self.tmp / "run.sh")}),
                            ("transcribe", {"files": [str(audio)], "out": str(existing)}),
                            ("transcribe", {"files": [str(audio)], "out": str(self.tmp / ".bashrc")}),
                            ("live_start", {"out": str(existing)})):
            self.refused(name, **given)
        self.assertEqual(existing.read_text(encoding="utf-8"), "важное")
        self.ok("say", text="да", out=str(self.tmp / "ответ.ogg"))

    def test_transcript_not_overwritten(self):
        """speakers=true: расшифровка рядом с записью, прежняя (может быть, уже с именами) не затирается (#42)."""
        audio = self.sound()
        audio.with_suffix(".txt").write_text("[00:00:01] Анна: привет", encoding="utf-8")
        text = self.ok("transcribe", files=[str(audio)], speakers=True)
        self.assertIn(f"# сохранено в {self.tmp / 'звонок-2.txt'}", text)


class FailedToolTest(McpCase):
    def environment(self):
        return {"FAKE_VOICES": "сбой"}

    def test_report_offered(self):
        """Команда упала не по вине пользователя: предложить сообщить об ошибке (#166)."""
        self.assertIn("инструмент report даст файл отчёта", self.refused("voices"))


class ListenTest(McpCase):
    def test_collects_phrases_then_times_out(self):
        text = self.ok("listen", timeout=5, pause=1)
        self.assertEqual(text.splitlines(), ["[10:00:00] привет", "[10:00:01] как дела"])
        self.assertIn("за 0.3 с пользователь ничего не сказал", self.ok("listen", timeout=0.3))
        self.assertEqual(self.ok("stop_listening"), "микрофон закрыт")
        self.assertEqual(self.ok("stop_listening"), "микрофон и так не слушается")
        self.assertEqual(len(self.client.started("chat")), 1)

    def test_waits_while_user_speaks(self):
        """Пауза посреди реплики: listen не возвращает первую часть, пока пользователь говорит (#45)."""
        text = self.ok("listen", timeout=5, pause=1, mic="пауза")
        self.assertEqual(text.splitlines(), ["[10:00:00] сначала сделай сборку", "[10:00:03] а потом прогони тесты"])

    def test_other_microphone_reopens(self):
        self.ok("listen", timeout=0.1)
        first = self.process_of("chat")
        self.ok("listen", timeout=0.1, mic="тихо")
        self.assert_gone(first)
        self.ok("listen", timeout=0.1)  # без mic - тот, что уже открыт
        self.assertEqual(len(self.client.started("chat")), 2)

    def test_parallel_calls_start_one_chat(self):
        """listen одновременно: один `bormo chat`, второй не остаётся сиротой с микрофоном."""
        for id_ in [self.call("listen", timeout=0.3) for _ in range(4)]:
            self.assertFalse(self.result(id_)[1])
        (pid,) = self.client.started("chat")
        self.assertEqual(self.ok("stop_listening"), "микрофон закрыт")
        self.assert_gone(pid)

    def test_stopped_while_waiting(self):
        """stop_listening, пока listen ждёт: listen кончается сообщением, а не ошибкой."""
        listen = self.call("listen", timeout=30, mic="тихо")
        self.process_of("chat")
        self.assertEqual(self.ok("stop_listening"), "микрофон закрыт")
        text, is_error = self.result(listen)
        self.assertFalse(is_error, text)
        self.assertIn("микрофон закрыт", text)


class LiveTest(McpCase):
    def test_live(self):
        self.assertIn("микрофон не найден", self.refused("live_start", mic="нет такого"))
        text = self.ok("live_start")
        self.assertEqual(text.splitlines()[1:], ["# собеседник: выход", "# я: микрофон"])
        self.refused("live_start")  # второй раз - нельзя
        self.assertEqual(self.ok("live_read", wait=3), "[10:00:00 собеседник] здравствуйте")
        self.assertEqual(self.ok("live_read"), "новых фраз нет")
        text = self.ok("live_stop")
        self.assertRegex(text, r"^# расшифровка остановлена, файл .*live-[\d-]+\.txt$")
        self.assertEqual(Path(text.split("файл ")[1]).parent, self.tmp)
        self.assertEqual(self.ok("live_stop"), "расшифровка не запущена")
        self.refused("live_read")

    def test_own_labels(self):
        """me и them: live_start ждёт строки устройств с этими подписями (#143)."""
        started = time.monotonic()
        text = self.ok("live_start", me="Максим", them="Клиент")
        self.assertEqual(text.splitlines()[1:], ["# Клиент: выход", "# Максим: микрофон"])
        self.assertLess(time.monotonic() - started, 10)  # не до срока ожидания

    def test_cancelled_start_stops_live(self):
        """Клиент отменил live_start, пока расшифровка запускается: bormo live не остаётся работать."""
        id_ = self.call("live_start", me="медленно")
        pid = self.process_of("live")
        self.client.send("notifications/cancelled", {"requestId": id_}, id_=False)
        self.assert_gone(pid)
        self.ok("listen", timeout=0.3)  # разговор с агентом снова доступен
        self.assertIsNone(self.client.answer(id_, timeout=0))

    def test_no_listen_during_call(self):
        self.ok("listen", timeout=1, pause=0.5)
        chat = self.process_of("chat")
        self.ok("live_start")
        self.assert_gone(chat)  # реплики собеседникам - не указания агенту
        self.assertIn("расшифровка звонка", self.refused("listen", timeout=1))
        self.ok("live_stop")
        self.ok("listen", timeout=0.3)

    def test_stopped_while_reading(self):
        """live_stop, пока live_read ждёт фразы: live_read кончается сообщением, а не ошибкой сервера."""
        self.ok("live_start")
        self.assertEqual(self.ok("live_read", wait=3), "[10:00:00 собеседник] здравствуйте")
        read = self.call("live_read", wait=30)
        time.sleep(0.5)  # чтобы live_read уже ждал
        self.assertIn("расшифровка остановлена", self.ok("live_stop"))
        text, is_error = self.result(read)
        self.assertFalse(is_error, text)
        self.assertIn("расшифровка остановлена", text)


class BundleTest(McpCase):
    """Расширение Claude Desktop (mcpb/): инструменты и версии те же, что у пакета (#102)."""

    def test_manifest_matches_package(self):
        manifest = json.loads((ROOT / "mcpb" / "manifest.json").read_text(encoding="utf-8"))
        tools = self.request("tools/list")["result"]["tools"]
        self.assertEqual([t["name"] for t in manifest["tools"]], [t["name"] for t in tools])
        version = re.search(r'^version = "(.+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)[1]
        self.assertEqual(manifest["version"], version)
        self.assertIn(f'"bormotograf=={version}"', (ROOT / "mcpb" / "pyproject.toml").read_text(encoding="utf-8"))
        for name in (".claude-plugin/plugin.json", "gemini-extension.json"):
            self.assertEqual(json.loads((ROOT / name).read_text(encoding="utf-8"))["version"], version, name)


if __name__ == "__main__":
    unittest.main()
