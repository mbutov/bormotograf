"""bormo stop (#116): какие процессы - bormo, кого не трогать, остановка."""

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from bormotograf.commands import stopall
from bormotograf.system import procs

APP = "/Users/u/Library/Application Support/bormotograf/Бормотограф.app/Contents/MacOS/bormotograf"


class IsBormoTest(unittest.TestCase):
    def test_bormo_processes(self):
        for exe, line in [
            ("bormo", "/usr/bin/python3 /home/u/.local/bin/bormo chat"),  # Linux: comm скрипта
            ("python3", "/usr/bin/python3 -m bormotograf.cli --idle 30"),
            ("/opt/homebrew/Frameworks/Python.framework/Versions/3.13/Resources/Python.app/Contents/MacOS/Python",
             "/opt/homebrew/bin/python3.13 /Users/u/.local/bin/bormo live -o x.txt"),
            ("python.exe", '"C:\\Users\\u\\venv\\Scripts\\python.exe" "C:\\Users\\u\\venv\\Scripts\\bormo.exe" chat'),
            ("bormo.exe", '"C:\\Users\\u\\.local\\bin\\bormo.exe" record'),
            (APP, f"{APP} host -- /venv/bormotograf_native/bormotograf supervise --home /h -- /usr/bin/python3 -P"),
            ("bormotograf", "/venv/bormotograf_native/bormotograf supervise --home /h --journals /j -- python3 -P"),
            ("bormotograf.exe", '"C:\\venv\\Lib\\site-packages\\bormotograf_native\\bormotograf.exe" mic --aec'),
            ("python3", "/usr/bin/python3 /home/u/.local/bin/bormotograf serve"),  # uvx bormotograf
        ]:
            self.assertTrue(procs.is_bormo(exe, line), line)

    def test_other_processes(self):
        for exe, line in [
            ("git", "git commit -m fix bormo stop"),
            ("vim", "vim bormo"),
            ("python3", "python3 /tmp/aec_bench.py"),
            ("python3", "python3 -m pytest tests/test_bormotograf.py"),
            ("bash", "bash -c bormo say привет"),
            ("cargo", "cargo build -p bormotograf"),
            ("vim", "vim native/bormotograf/src/main.rs"),
            # путь на /bormotograf или /bormo среди аргументов чужой программы (#130)
            ("python3", "python3 -m pytest /home/u/src/bormotograf"),
            ("python3", "python3 -m http.server --directory /srv/bormo"),
            ("python3", "python3 -m venv /tmp/bormo"),
            ("python3", "python3 tool.py /home/u/bormotograf"),
            ("python3", "python3 -c import bormotograf /x/bormo"),
            ("python3", "python3 -m bormotograf-x"),
        ]:
            self.assertFalse(procs.is_bormo(exe, line), line)

    def test_paths_with_spaces(self):
        """Путь к Python или к bormo с пробелом: в Linux аргументы в кавычках, в macOS ps - как есть (#130)."""
        py = "/home/John Smith/.local/share/uv/tools/bormotograf/bin/python"
        self.assertTrue(procs.is_bormo("python", f'"{py}" -m bormotograf.cli'))
        self.assertTrue(procs.is_bormo(py, f"{py} -m bormotograf.cli serve --foreground"))
        self.assertTrue(procs.is_bormo("python3", 'python3 "/Users/John Smith/.local/bin/bormo" chat'))
        self.assertTrue(procs.is_mcp(py, f"{py} -m bormotograf mcp"))

    def test_pid_is_bormo(self):
        self.assertFalse(procs.pid_is_bormo(os.getpid()))  # процесс тестов - не bormo

    def test_python_options_before_script(self):
        for line in ["python3 -u -X utf8 /home/u/.local/bin/bormo chat",
                     "python3 -I -W ignore -m bormotograf.cli --idle 30",
                     "python3 -mbormotograf.cli"]:
            self.assertTrue(procs.is_bormo("python3", line), line)


class IsMcpTest(unittest.TestCase):
    def test_mcp_is_the_command(self):
        for exe, line in [
            ("bormo", "python3 /home/u/.local/bin/bormo mcp"),
            ("python3", "/usr/bin/python3 /home/u/.local/bin/bormotograf mcp"),
            ("bormo.exe", '"C:\\Users\\u\\.local\\bin\\bormo.exe" mcp'),
            ("python3", "python3 -m bormotograf mcp"),
        ]:
            self.assertTrue(procs.is_mcp(exe, line), line)

    def test_mcp_as_a_word_of_another_command(self):
        for exe, line in [
            ("bormo", "python3 /home/u/.local/bin/bormo say слово mcp"),  # (#130)
            ("bormo", "python3 /home/u/.local/bin/bormo chat -o mcp"),
        ]:
            self.assertFalse(procs.is_mcp(exe, line), line)


class TargetsTest(unittest.TestCase):
    TABLE = (
        (1, 0, "init", "init"),
        (10, 1, "zsh", "zsh"),
        (11, 10, "bormo.exe", "bormo.exe stop"),  # лаунчер команды stop
        (12, 11, "python", "python bormo.exe stop"),  # сама команда stop
        (20, 1, "bormo", "python3 /bin/bormo record"),
        (21, 20, "ffmpeg", "ffmpeg -i tcp://127.0.0.1:5000 fd:"),  # потомок - тоже
        (30, 1, "bormo", "python3 /bin/bormo mcp"),  # клиент держит
        (31, 30, "bormotograf", "/venv/lib/bormotograf_native/bormotograf supervise --home /h"),
        (40, 1, "bormo", "python3 /bin/bormo chat"),
        (41, 40, "bormotograf", "/venv/lib/bormotograf_native/bormotograf mic --rate 16000"),
        (50, 1, "firefox", "firefox"),
    )

    def test_bormo_and_children_except_self_and_mcp(self):
        self.assertEqual(sorted(stopall.targets(self.TABLE, 12)), [20, 21, 31, 40, 41])

    def test_spared_recording(self):
        """Запись ещё дописывает файл: её и её процессы не трогать."""
        self.assertEqual(sorted(stopall.targets(self.TABLE, 12, spare=[20])), [31, 40, 41])


class ProcessesTest(unittest.TestCase):
    def test_finds_running_bormo_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "bormo"
            script.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
            proc = subprocess.Popen([sys.executable, str(script)])
            self.addCleanup(proc.wait)
            self.addCleanup(proc.kill)
            time.sleep(0.3)
            table = procs.processes()
            pids = {pid for pid, *_ in table}
            self.assertIn(os.getpid(), pids)
            self.assertIn(proc.pid, stopall.targets(table, os.getpid()))

            # остановка - только подменного: настоящие процессы bormo на этой машине не трогать
            with mock.patch.object(procs, "processes", return_value=[r for r in table if r[0] == proc.pid]), \
                    mock.patch("bormotograf.commands.record.running", return_value=None), \
                    mock.patch("bormotograf.client.server.stop") as server_stop, \
                    mock.patch.object(stopall, "GRACE_S", 0.5):  # свой потомок до wait - зомби, "жив"
                self.assertEqual(stopall.stop_all(), 0)
            server_stop.assert_called_once_with(quiet=True)
            proc.wait(5)


    @unittest.skipUnless(Path("/proc/self/stat").exists(), "только Linux")
    def test_linux_without_ps(self):
        """Linux: процессы из /proc - в минимальной системе ps нет (#123)."""
        with mock.patch.object(procs.subprocess, "run", side_effect=FileNotFoundError("ps")):
            table = procs.processes()
        me = next(row for row in table if row[0] == os.getpid())
        self.assertEqual(me[1], os.getppid())
        self.assertIn("unittest", me[3])


if __name__ == "__main__":
    unittest.main()
