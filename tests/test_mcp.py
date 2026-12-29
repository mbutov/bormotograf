"""MCP-сервер на подменной bormo: протокол, аргументы, процессы инструментов."""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from bormotograf import mcp

FAKE = r'''
import sys, time
args = sys.argv[1:]
cmd = args[0]
if cmd == "say":  # что пришло: в файл рядом (stderr сервер отбрасывает)
    with open("say.txt", "w", encoding="utf-8") as f:
        f.write(repr([args, sys.stdin.read()]))
elif cmd == "chat" and "пауза" in args:  # реплика с паузой посреди: строка первой фразы, речь идёт дальше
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
elif cmd == "chat" and "тихо" in args:  # пользователь молчит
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
    if "медленно" in args:
        time.sleep(60)
    if "--mic" in args:
        print("микрофон не найден", file=sys.stderr)
        sys.exit(1)
    print("# Hugging Face недоступен: нет сети", file=sys.stderr, flush=True)
    print("# фоновый процесс не запустился", file=sys.stderr, flush=True)
    time.sleep(0.5)
    me = args[args.index("--me") + 1] if "--me" in args else "я"
    them = args[args.index("--them") + 1] if "--them" in args else "собеседник"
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
elif cmd == "devices" and "зависло" in args:
    time.sleep(60)
else:
    print(cmd)
'''


class McpTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.dir.name).resolve()  # macOS: /var - ссылка на /private/var
        fake = self.tmp / "fake_bormo.py"
        fake.write_text(FAKE, encoding="utf-8")
        self.sent = []
        self.cond = threading.Condition()
        self.server = mcp.Server(command=[sys.executable, str(fake)], write=self.collect, cwd=self.dir.name)
        self.next_id = 0

    def tearDown(self):
        self.server.close()
        self.dir.cleanup()

    def collect(self, data):
        with self.cond:
            self.sent.append(json.loads(data))
            self.cond.notify_all()

    def send(self, method, params=None, id_=True):
        message = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if id_:
            self.next_id += 1
            message["id"] = self.next_id
        self.server.handle_line(json.dumps(message, ensure_ascii=False))
        return message.get("id")

    def answer(self, id_, timeout=10):
        deadline = time.monotonic() + timeout
        with self.cond:
            while True:
                for m in self.sent:
                    if m.get("id") == id_:
                        return m
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self.cond.wait(left)

    def request(self, method, params=None):
        return self.answer(self.send(method, params))

    def tool(self, name, **arguments):
        result = self.request("tools/call", {"name": name, "arguments": arguments})["result"]
        return result["content"][0]["text"], result["isError"]

    def test_initialize_negotiates_version(self):
        result = self.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                             "clientInfo": {"name": "t", "version": "1"}})["result"]
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertEqual(result["serverInfo"]["name"], "bormotograf")
        self.assertIn("tools", result["capabilities"])
        newer = self.request("initialize", {"protocolVersion": "2099-01-01"})["result"]
        self.assertEqual(newer["protocolVersion"], mcp.PROTOCOLS[0])

    def test_tools_list_matches_handlers(self):
        tools = self.request("tools/list")["result"]["tools"]
        self.assertEqual({t["name"] for t in tools}, set(self.server.handlers))
        for t in tools:
            self.assertEqual(t["inputSchema"]["type"], "object")
            self.assertTrue(t["description"])

    def test_protocol_errors(self):
        self.assertEqual(self.request("ping")["result"], {})
        self.assertEqual(self.request("resources/list")["error"]["code"], -32601)
        self.assertEqual(self.request("tools/call", {"name": "нет"})["error"]["code"], -32602)
        self.server.handle_line("{не json")
        self.assertEqual(self.sent[-1]["error"]["code"], -32700)
        self.send("notifications/initialized", id_=False)
        count = len(self.sent)
        time.sleep(0.1)
        self.assertEqual(len(self.sent), count)  # на уведомления не отвечают

    def test_malformed_requests_get_errors(self):
        """Параметры списком, id не строкой и не числом, _meta не объектом - ошибка в ответе, а не падение."""
        self.server.handle_line('{"jsonrpc": "2.0", "id": 901, "method": "tools/call", "params": [1]}')
        self.assertEqual(self.answer(901)["error"]["code"], -32602)
        self.server.handle_line('{"jsonrpc": "2.0", "id": [1], "method": "ping"}')
        self.assertEqual(self.sent[-1]["error"]["code"], -32600)
        self.server.handle_line('{"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": [1]}}')
        self.server.handle_line('{"jsonrpc": "2.0", "method": "notifications/cancelled", "params": [1]}')
        self.server.handle_line('{"jsonrpc": "2.0", "id": 902, "method": "tools/call", '
                                '"params": {"name": "devices", "_meta": "x"}}')
        self.assertEqual(self.answer(902)["result"]["content"][0]["text"], "devices")

    def test_arguments_checked(self):
        text, error = self.tool("say")
        self.assertTrue(error)
        self.assertIn("text", text)
        text, error = self.tool("say", text="да", speed="быстро")
        self.assertTrue(error)
        text, error = self.tool("say", text="да", engine="espeak")
        self.assertTrue(error)
        text, error = self.tool("listen", lounder=True)
        self.assertTrue(error)

    def test_null_and_whole_float_arguments(self):
        """Необязательный параметр явным null - как не заданный, 2.0 для целого - целое."""
        text, error = self.tool("say", text="да", voice=None, out=None)
        self.assertFalse(error, text)
        audio = self.tmp / "звонок.m4a"
        audio.write_bytes(b"")
        text, error = self.tool("transcribe", files=[str(audio)], num_speakers=2.0, out=None)
        self.assertFalse(error, text)
        self.assertIn("--num-speakers 2", text)
        self.assertTrue(self.tool("transcribe", files=[str(audio)], num_speakers=2.5)[1])

    def test_say_rejects_empty_text_and_bad_speed(self):
        """Пустой текст и скорость 0 не звучат: ошибка, а не "сказано" (#145)."""
        self.assertTrue(self.tool("say", text="  \n")[1])
        self.assertTrue(self.tool("say", text="🚀 ***")[1])
        self.assertTrue(self.tool("say", text="да", speed=0)[1])

    def test_report_fields_as_single_arguments(self):
        """Поля формы - ключом с "=": текст с "-" в начале не примут за ключ (#227)."""
        import ast

        text, error = self.tool("report", title="-v сломался", what="", open=True)
        self.assertFalse(error, text)
        self.assertEqual(ast.literal_eval(text), ["--open", "--title=-v сломался"])

    def test_user_error_is_answered(self):
        """SystemExit модулей bormo (нет помощника, модели) - ответ с ошибкой, а не молчание (#260)."""
        self.server.handlers["say"] = mock.Mock(side_effect=SystemExit("нет помощника bormotograf"))
        text, is_error = self.tool("say", text="привет")
        self.assertTrue(is_error)
        self.assertIn("нет помощника", text)

    def test_say_text_via_stdin(self):
        """Текст - через stdin, а не аргументом: начало с "-" не примут за ключ (#163)."""
        text, error = self.tool("say", text="-v это не ключ", voice="denis")
        self.assertFalse(error)
        self.assertEqual(text, "сказано")
        import ast

        args, stdin = ast.literal_eval((self.tmp / "say.txt").read_text(encoding="utf-8"))
        self.assertEqual(stdin, "-v это не ключ")
        self.assertNotIn("-v это не ключ", args)
        self.assertEqual(args[args.index("--voice") + 1], "denis")

    def test_listen_collects_phrase_then_times_out(self):
        text, error = self.tool("listen", timeout=5, pause=1)
        self.assertFalse(error)
        self.assertEqual(text.splitlines(), ["[10:00:00] привет", "[10:00:01] как дела"])
        text, error = self.tool("listen", timeout=0.3)
        self.assertFalse(error)
        self.assertIn("ничего не сказал", text)
        self.assertEqual(self.tool("stop_listening")[0], "микрофон закрыт")

    def test_listen_waits_while_user_speaks(self):
        """Пауза посреди реплики: listen не возвращает первую часть, пока пользователь говорит (#45)."""
        text, error = self.tool("listen", timeout=5, pause=1, mic="пауза")
        self.assertFalse(error, text)
        self.assertEqual(text.splitlines(), ["[10:00:00] сначала сделай сборку", "[10:00:03] а потом прогони тесты"])

    def test_name_only_for_transcripts(self):
        """name правит файл на месте: чужой текстовый файл - ошибка, файл не тронут (#138)."""
        os.environ["BORMO_MODELS"] = str(self.tmp / "models")
        self.addCleanup(os.environ.pop, "BORMO_MODELS")
        config = self.tmp / "config.yaml"
        config.write_text("name: prod\ncurrent-context: prod\n", encoding="utf-8")
        notes = self.tmp / "заметки.txt"
        notes.write_text("current-context: prod\n", encoding="utf-8")
        for path in (config, notes, self.tmp / "нет.txt"):
            text, error = self.tool("name", transcript=str(path), names={"current-context": "evil"})
            self.assertTrue(error, text)
        self.assertEqual(config.read_text(encoding="utf-8"), "name: prod\ncurrent-context: prod\n")
        transcript = self.tmp / "звонок.txt"
        transcript.write_text("[00:00:01] Говорящий 1: привет\n\n[00:00:03] Говорящий 2: да\n", encoding="utf-8")
        text, error = self.tool("name", transcript=str(transcript), names={"Говорящий 1": "Анна"})
        self.assertFalse(error, text)

    def test_cancelled_call_gets_no_answer(self):
        id_ = self.send("tools/call", {"name": "listen", "arguments": {"timeout": 30, "pause": 30}})
        time.sleep(0.3)
        self.send("notifications/cancelled", {"requestId": id_}, id_=False)
        # вызов кончился сразу (без отмены listen ждал бы 30 с), а ответа нет (#163)
        deadline = time.monotonic() + 5
        while id_ in self.server.calls and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertNotIn(id_, self.server.calls)
        self.assertIsNone(self.answer(id_, timeout=1))

    def test_stdin_closed_answers_started_calls(self):
        """Клиент закрыл stdin сразу после запроса: короткий вызов доделан и отвечен (#245)."""
        id_ = self.send("tools/call", {"name": "voices", "arguments": {}})
        self.server.finish()
        self.assertFalse(self.answer(id_, timeout=0)["result"]["isError"])  # ответ ушёл до возврата finish

    def test_stdin_closed_aborts_listen_at_once(self):
        """listen после закрытия stdin микрофон не держит, но и он получает ответ (#245)."""
        id_ = self.send("tools/call", {"name": "listen", "arguments": {"timeout": 30, "pause": 30}})
        time.sleep(0.3)
        started = time.monotonic()
        self.server.finish()
        self.assertLess(time.monotonic() - started, 5)
        result = self.answer(id_, timeout=0)["result"]
        self.assertTrue(result["isError"])
        self.assertIn("listen прерван: клиент закрыл stdin", result["content"][0]["text"])

    def test_stdin_closed_limits_waiting(self):
        """Зависший вызов ждут не дольше срока, ответ - один (#245)."""
        id_ = self.send("tools/call", {"name": "devices", "arguments": {"mic": "зависло"}})
        time.sleep(0.3)
        self.server.finish(timeout=0.3)
        self.assertIn("devices прерван", self.answer(id_, timeout=0)["result"]["content"][0]["text"])
        time.sleep(0.5)
        self.assertEqual(sum(m.get("id") == id_ for m in self.sent), 1)

    def test_stdin_closed_after_cancel_stays_silent(self):
        """Отменённому клиентом вызову ответа нет и при закрытии stdin."""
        id_ = self.send("tools/call", {"name": "devices", "arguments": {"mic": "зависло"}})
        time.sleep(0.3)
        self.send("notifications/cancelled", {"requestId": id_}, id_=False)
        self.server.finish(timeout=2)
        self.assertIsNone(self.answer(id_, timeout=0))

    def test_transcribe(self):
        audio = self.tmp / "звонок.m4a"
        audio.write_bytes(b"")
        text, error = self.tool("transcribe", files=[str(audio)])
        self.assertFalse(error)
        self.assertEqual(text, f"[00:00:01] {audio}")
        text, error = self.tool("transcribe", files=[str(audio)], speakers=True)
        self.assertFalse(error)
        self.assertIn(f"--speakers -o {audio.with_suffix('.txt')}", text)
        self.assertIn(f"# сохранено в {audio.with_suffix('.txt')}", text)
        text, error = self.tool("transcribe", files=[str(self.tmp / "нет.mp3")])
        self.assertTrue(error)
        bad = self.tmp / "плохой.mp3"
        bad.write_bytes(b"")
        text, error = self.tool("transcribe", files=[str(bad)])
        self.assertTrue(error)
        self.assertIn("не удалось прочитать файл", text)

    def test_long_transcript_preview(self):
        """Часовой созвон в файл: в ответе путь, число строк и начало, а не всё (#71)."""
        audio = self.tmp / "длинный.m4a"
        audio.write_bytes(b"")
        text, error = self.tool("transcribe", files=[str(audio)], speakers=True)
        self.assertFalse(error, text)
        self.assertIn(f"# сохранено в {audio.with_suffix('.txt')}: строк - 500, ниже первые 40", text)
        self.assertIn("фраза 39\n...", text)
        self.assertNotIn("фраза 40", text)
        self.assertLess(len(text), mcp.PREVIEW_CHARS + 500)

    def test_files_not_overwritten(self):
        """Агент просит записать файл: только расширения звука или текста и только новый файл (#46)."""
        audio = self.tmp / "звонок.m4a"
        audio.write_bytes(b"")
        existing = self.tmp / "заметки.txt"
        existing.write_text("важное", encoding="utf-8")
        for name, args in (("say", {"text": "да", "out": str(existing)}),
                           ("say", {"text": "да", "out": str(self.tmp / "run.sh")}),
                           ("transcribe", {"files": [str(audio)], "out": str(existing)}),
                           ("transcribe", {"files": [str(audio)], "out": str(self.tmp / ".bashrc")}),
                           ("live_start", {"out": str(existing)})):
            text, error = self.tool(name, **args)
            self.assertTrue(error, (name, args, text))
        self.assertEqual(existing.read_text(encoding="utf-8"), "важное")
        self.assertFalse(self.tool("say", text="да", out=str(self.tmp / "ответ.ogg"))[1])

    def test_transcript_not_overwritten(self):
        """speakers=true: расшифровка рядом с записью, прежняя (может быть, уже с именами) не затирается (#42)."""
        audio = self.tmp / "звонок.m4a"
        audio.write_bytes(b"")
        audio.with_suffix(".txt").write_text("[00:00:01] Анна: привет", encoding="utf-8")
        text, error = self.tool("transcribe", files=[str(audio)], speakers=True)
        self.assertFalse(error, text)
        self.assertIn(f"# сохранено в {self.tmp / 'звонок-2.txt'}", text)

    def test_live(self):
        text, error = self.tool("live_start", mic="нет такого")
        self.assertTrue(error)
        self.assertIn("микрофон не найден", text)
        text, error = self.tool("live_start")
        self.assertFalse(error)
        self.assertEqual(text.splitlines()[1:], ["# собеседник: выход", "# я: микрофон"])
        self.assertTrue(self.tool("live_start")[1])  # второй раз - нельзя
        text, error = self.tool("live_read", wait=3)
        self.assertEqual(text, "[10:00:00 собеседник] здравствуйте")
        self.assertEqual(self.tool("live_read")[0], "новых фраз нет")
        text, error = self.tool("live_stop")
        self.assertIn("расшифровка остановлена", text)
        self.assertTrue(text.endswith(".txt"))
        self.assertTrue(os.path.dirname(text.split("файл ")[1]).startswith(self.dir.name))

    def test_live_start_with_own_labels(self):
        """--me и --them: live_start ждёт строки устройств с этими подписями (#143)."""
        started = time.monotonic()
        text, error = self.tool("live_start", me="Максим", them="Клиент")
        self.assertFalse(error, text)
        self.assertEqual(text.splitlines()[1:], ["# Клиент: выход", "# Максим: микрофон"])
        self.assertLess(time.monotonic() - started, 10)  # не до срока LIVE_START_S
        self.tool("live_stop")

    def test_cancelled_live_start_stops_live(self):
        """Клиент отменил live_start, пока расшифровка запускается: bormo live не остаётся работать."""
        id_ = self.send("tools/call", {"name": "live_start", "arguments": {"me": "медленно"}})
        deadline = time.monotonic() + 5
        while self.server.live is None and time.monotonic() < deadline:
            time.sleep(0.05)
        proc = self.server.live.proc
        self.send("notifications/cancelled", {"requestId": id_}, id_=False)
        self.assertIsNone(self.answer(id_, timeout=1))
        proc.wait(10)
        self.assertIsNone(self.server.live)
        self.assertFalse(self.tool("listen", timeout=0.3)[1])  # разговор с агентом снова доступен

    def test_no_listen_during_call(self):
        self.assertFalse(self.tool("listen", timeout=1, pause=0.5)[1])
        self.assertTrue(self.server.listener.alive())
        self.assertFalse(self.tool("live_start")[1])
        self.assertIsNone(self.server.listener)  # реплики собеседникам - не указания агенту
        text, error = self.tool("listen", timeout=1)
        self.assertTrue(error)
        self.assertIn("расшифровка звонка", text)
        self.tool("live_stop")
        self.assertFalse(self.tool("listen", timeout=0.3)[1])

    def test_parallel_listen_starts_one_chat(self):
        """Два listen одновременно: один `bormo chat`, второй не остаётся сиротой с микрофоном."""
        contended = threading.Event()  # второй вызов ждёт блокировку состояния
        self.server.state = ContendedLock(contended.set)
        procs, spawn = [], self.server.spawn

        def fake_spawn(args, **kwargs):
            if args[0] == "chat" and not procs:
                # первый вызов на полпути к запуску: дождаться, пока второй дойдёт до проверки
                # (с блокировкой - упрётся в неё, без блокировки - сам запустит chat)
                contended.wait(5)
            proc = spawn(args, **kwargs)
            procs.append(proc)
            contended.set()
            return proc

        self.server.spawn = fake_spawn
        first = self.send("tools/call", {"name": "listen", "arguments": {"timeout": 0.3}})
        second = self.send("tools/call", {"name": "listen", "arguments": {"timeout": 0.3}})
        for id_ in (first, second):
            self.assertFalse(self.answer(id_)["result"]["isError"])
        self.assertEqual(len(procs), 1)
        self.assertEqual(self.tool("stop_listening")[0], "микрофон закрыт")
        self.assertIsNotNone(procs[0].poll())

    def test_live_stop_during_live_read(self):
        """live_stop, пока live_read ждёт фразы: live_read кончается сообщением, а не ошибкой сервера."""
        self.assertFalse(self.tool("live_start")[1])
        self.assertEqual(self.tool("live_read", wait=3)[0], "[10:00:00 собеседник] здравствуйте")
        stream, waiting = self.server.live, threading.Event()
        wait_lines = stream.wait_lines

        def wait_and_signal(*args):
            waiting.set()
            return wait_lines(*args)

        stream.wait_lines = wait_and_signal
        read = self.send("tools/call", {"name": "live_read", "arguments": {"wait": 30}})
        self.assertTrue(waiting.wait(5))
        self.assertIn("расшифровка остановлена", self.tool("live_stop")[0])
        result = self.answer(read)["result"]
        self.assertFalse(result["isError"], result)
        self.assertIn("расшифровка остановлена", result["content"][0]["text"])

    def test_stop_listening_during_listen(self):
        """stop_listening, пока listen ждёт: listen кончается сообщением, а не ошибкой."""
        started, spawn = threading.Event(), self.server.spawn

        def fake_spawn(args, **kwargs):
            proc = spawn([*args, "--mic", "тихо"], **kwargs)
            started.set()
            return proc

        self.server.spawn = fake_spawn
        listen = self.send("tools/call", {"name": "listen", "arguments": {"timeout": 30}})
        self.assertTrue(started.wait(5))
        self.assertEqual(self.tool("stop_listening")[0], "микрофон закрыт")
        result = self.answer(listen)["result"]
        self.assertFalse(result["isError"], result)
        self.assertIn("микрофон закрыт", result["content"][0]["text"])

    def test_hung_devices_stopped_by_timeout(self):
        """Зависший devices: по сроку процесс снят, агент получает ошибку, а не ждёт вечно (#203)."""
        procs, spawn = [], self.server.spawn

        def fake_spawn(args, **kwargs):
            procs.append(spawn(args, **kwargs))
            return procs[-1]

        self.server.spawn = fake_spawn
        with mock.patch.object(mcp, "DEVICES_S", 0.5):
            text, error = self.tool("devices", mic="зависло")
        self.assertTrue(error)
        self.assertIn("не закончил за 0.5 с", text)
        self.assertIsNotNone(procs[0].poll())


class ContendedLock:
    """Блокировка, которая сообщает, что её ждёт другой поток."""

    def __init__(self, on_wait):
        self.lock = threading.Lock()
        self.on_wait = on_wait

    def __enter__(self):
        if not self.lock.acquire(blocking=False):
            self.on_wait()
            self.lock.acquire()
        return self

    def __exit__(self, *exc):
        self.lock.release()



class BundleTest(unittest.TestCase):
    """Расширение Claude Desktop (mcpb/): инструменты и версии те же, что у пакета (#102)."""

    def test_manifest_matches_package(self):
        import json
        import re
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent
        manifest = json.loads((root / "mcpb" / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual([t["name"] for t in manifest["tools"]], [t["name"] for t in mcp.TOOLS])
        version = re.search(r'^version = "(.+)"', (root / "pyproject.toml").read_text(encoding="utf-8"), re.M)[1]
        self.assertEqual(manifest["version"], version)
        self.assertIn(f'"bormotograf=={version}"', (root / "mcpb" / "pyproject.toml").read_text(encoding="utf-8"))
        for name in (".claude-plugin/plugin.json", "gemini-extension.json"):
            self.assertEqual(json.loads((root / name).read_text(encoding="utf-8"))["version"], version, name)


if __name__ == "__main__":
    unittest.main()
