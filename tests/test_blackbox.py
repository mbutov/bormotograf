"""Команда bormo снаружи, как её видит пользователь: запуск и сравнение вывода с эталоном.

Не импортирует bormotograf: проверяет любую сборку команды. По умолчанию -
bormo рядом с этим Python (окружение разработки), другую сборку задаёт
BORMO_BIN - путь к исполняемому файлу. Эталоны - tests/golden/ (golden.py).

Команды и ключи, переменные из справки и инструменты MCP - то, что обещает
совместимость с 1.0 (docs/index.md): пропавшее из эталона - несовместимое
изменение. Добавленное в bormo вписать в эталон:
BORMO_GOLDEN_UPDATE=1 python -m unittest test_blackbox (из tests/), затем
просмотреть git diff.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import golden

PARALLEL = 4
TIMEOUT_S = 60
OPTION_LINE = re.compile(r"^  +(-[^ ].*)$")
OPTION = re.compile(r"(?<![\w-])(--?[A-Za-z][\w-]*)(?: \{([^}]*)\})?")
ENV = re.compile(r"\b(BORMO_[A-Z_]+|HF_ENDPOINT)\b")
MCP_LIST = [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                        "clientInfo": {"name": "test", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]


def bormo_command():
    """Команда bormo под проверкой: BORMO_BIN или bormo окружения этого Python."""
    if os.environ.get("BORMO_BIN"):
        return [os.environ["BORMO_BIN"]]
    return [str(Path(sys.executable).with_name("bormo.exe" if sys.platform == "win32" else "bormo"))]


class BlackboxTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env = {**os.environ, "BORMO_MODELS": tmp.name, "BORMO_NO_UPDATE_CHECK": "1",
                    "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}

    def bormo(self, *args, stdin=None):
        """stdout команды; ненулевой код - провал теста с её stderr."""
        done = subprocess.run([*bormo_command(), *args], input=stdin, capture_output=True, text=True,
                              encoding="utf-8", env=self.env, timeout=TIMEOUT_S, check=False)
        self.assertEqual(done.returncode, 0, f"bormo {' '.join(args)}: {done.stderr}")
        return done.stdout

    def test_say_dry_run(self):
        """Чтение текста: say --dry-run на эталоне tests/golden/say-dry-run.jsonl."""
        cases = golden.cases("say-dry-run")
        with ThreadPoolExecutor(PARALLEL) as pool:
            spoken = list(pool.map(lambda case: self.bormo("say", "--dry-run", case["text"]).strip(), cases))
        for case, got in zip(cases, spoken):
            with self.subTest(text=case["text"]):
                self.assertEqual(got, case["spoken"])

    def test_say_dry_run_stress_by_engine(self):
        """Ударение в тексте (#242): Silero получает плюс перед гласной, Piper - слово без знаков."""
        text = "Это втор+ой за\u0301мок, 2+2 и C++."
        silero = self.bormo("say", "--dry-run", "--engine", "silero", text)
        # с поставленным Silero RUAccent добавит ударения и в остальные слова (#240)
        for part in ("втор+ой з+амок,", "два плюс два", "си++."):
            self.assertIn(part, silero)
        self.assertNotIn("\u0301", silero)
        self.assertEqual(self.bormo("say", "--dry-run", text).strip(), "Это второй замок, два плюс два и си++.")

    def test_commands_and_options(self):
        """Команды, их ключи и значения ключей из справки."""
        top = self.bormo("--help")
        commands = re.findall(r"^    ([a-z]+) {2,}", top, re.M)
        found = {command: options_of(self.bormo(command, "--help")) for command in commands}
        self.assert_golden("cli", found)

    def test_environment(self):
        """Переменные окружения из bormo --help."""
        self.assert_golden("environment", sorted(set(ENV.findall(self.bormo("--help")))))

    def test_mcp_tools(self):
        """Инструменты MCP-сервера и их параметры: имена, обязательные, допустимые значения."""
        out = self.bormo("mcp", stdin="".join(json.dumps(message) + "\n" for message in MCP_LIST))
        reply = next(json.loads(line) for line in out.splitlines() if '"id": 2' in line or '"id":2' in line)
        tools = {}
        for tool in reply["result"]["tools"]:
            schema = tool["inputSchema"]
            tools[tool["name"]] = {name: {"required": name in schema.get("required", []),
                                          **({"enum": spec["enum"]} if "enum" in spec else {})}
                                   for name, spec in sorted(schema.get("properties", {}).items())}
        self.assert_golden("mcp", tools)

    def assert_golden(self, name, found):
        """Сверка с tests/golden/<name>.json: пропавшее - несовместимо, новое - вписать в эталон."""
        path = golden.FOLDER / f"{name}.json"
        if os.environ.get("BORMO_GOLDEN_UPDATE"):
            path.write_text(json.dumps(found, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        expected = json.loads(path.read_text(encoding="utf-8"))
        missing, added = difference(expected, found), difference(found, expected)
        self.assertFalse(missing, f"пропало из bormo (несовместимо с обещанием 1.0): {missing}")
        self.assertFalse(added, f"новое в bormo - вписать в эталон {path.name} (BORMO_GOLDEN_UPDATE=1): {added}")


def options_of(help_text):
    """{ключ: [значения]} из раздела ключей справки команды."""
    found = {}
    for line in help_text.splitlines():
        match = OPTION_LINE.match(line)
        if match:
            for option, choices in OPTION.findall(match[1].split("  ")[0]):
                found[option] = choices.split(",") if choices else []
    return dict(sorted(found.items()))


def difference(left, right, path=""):
    """Что есть в left и нет в right: пути вида "say/--engine/silero"."""
    if isinstance(left, dict):
        if not isinstance(right, dict):
            return [path or "/"]
        return [item for key, value in left.items()
                for item in ([f"{path}/{key}"] if key not in right else difference(value, right[key], f"{path}/{key}"))]
    if isinstance(left, list):
        right = right if isinstance(right, list) else []
        return [f"{path}/{item}" for item in left if item not in right]
    return [] if left == right else [f"{path}={left}"]


if __name__ == "__main__":
    unittest.main()
