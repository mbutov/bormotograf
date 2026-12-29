"""Сторож фонового процесса: `bormo serve` запускает его, а он - рабочий процесс.

Рабочий процесс (модели, звук, распознавание) может упасть или зависнуть.
Сторож нарочно маленький - без numpy и моделей - и делает три вещи:

* запускает рабочий процесс, раз в PING_S проверяет, что тот отвечает, и
  перезапускает его при падении или зависании (не больше MAX_RESTARTS за
  RESTART_WINDOW_S, иначе сдаётся);
* держит процессы захвата звука (capture.py): они переживают падение
  рабочего, журнал продолжает писаться, и новый рабочий дочитывает его со
  своей позиции - фразы не теряются;
* когда рабочий завершился сам (простой, `bormo serve --stop`), закрывает
  захваты и выходит.

Рабочий процесс управляет захватами через сторожа: команды capture, release,
captures по локальному сокету с ключом (адрес - переменная BORMO_SUPERVISOR).
Закрыт stdin рабочего - сторожа нет, рабочий выходит; закрыт stdin захвата -
выходит захват: без хозяина микрофон не остаётся открытым.
"""

import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time

from ..core import programs

# Windows: дочерние процессы без своих окон консоли
NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
PING_S = 2.0
PING_FAILS = 3  # столько неответов подряд - завис
START_S = 120  # столько рабочему даётся на загрузку до первого ответа
MAX_RESTARTS = 5
RESTART_WINDOW_S = 60
WORKER_ID = "BORMO_WORKER_ID"  # метка запуска рабочего: он пишет её в server.json


class Supervisor:
    def __init__(self, worker_cmd, info_path, env=None, capture_cmd=None):
        """capture_cmd(kind, spec, host, path, flags) -> команда процесса захвата (подменяется в тестах)."""
        self.worker_cmd, self.info_path = worker_cmd, info_path
        self.capture_cmd = capture_cmd or _capture_cmd
        self.env = dict(env or os.environ)
        self.key = secrets.token_hex(16)
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.sock.settimeout(1.0)
        self.port = self.sock.getsockname()[1]
        self.captures = {}  # путь журнала -> (описание, процесс)
        self.muted = {}  # микрофоны, выключенные рабочим процессом: ключ -> команда, которая вернёт
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.leaving = threading.Event()  # рабочий выходит сам или остановлен: не проверять и не перезапускать
        self.halt = threading.Event()  # остановить рабочего (bormo serve --stop мимо него)
        self.worker = None
        self.restarts = []

    # --- захваты ------------------------------------------------------------

    def capture(self, kind, spec, host, path, flags=()):
        """flags - флаги микрофона: raw - процессу захвата, все - рабочему, который подхватит захват."""
        with self.lock:
            if path in self.captures:
                return
            proc = subprocess.Popen(self.capture_cmd(kind, spec, host, path, list(flags)), stdin=subprocess.PIPE,
                                    stdout=subprocess.DEVNULL, **NO_WINDOW)
            self.captures[path] = ({"kind": kind, "spec": spec, "host": host, "path": path,
                                    "flags": list(flags)}, proc)

    def release(self, path):
        with self.lock:
            item = self.captures.pop(path, None)
        if item:
            _close(item[1])
        from ..core import models

        models.remove_tree(path)  # звук разговора не храним

    def listing(self):
        with self.lock:
            return [dict(desc, alive=proc.poll() is None) for desc, proc in self.captures.values()]

    def unmute_all(self):
        """Рабочий процесс пропал посреди фразы - вернуть микрофоны."""
        from ..system import mute

        with self.lock:
            commands, self.muted = list(self.muted.values()), {}
        for command in commands:
            try:
                subprocess.run(command, capture_output=True, timeout=10, check=False, **NO_WINDOW)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if commands:
            print(f"# сторож: включила микрофоны, выключенные упавшим рабочим: {len(commands)}",
                  file=sys.stderr, flush=True)
        mute.restore_all()

    def release_all(self):
        for desc in self.listing():
            self.release(desc["path"])

    # --- управление ---------------------------------------------------------

    def _serve_control(self):
        while not self.stopping.is_set():
            try:
                conn, _ = self.sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn):
        try:
            conn.settimeout(10)
            data = b""
            while not data.endswith(b"\n"):
                chunk = conn.recv(65536)
                if not chunk:
                    return
                data += chunk
            msg = json.loads(data)
            if msg.get("key") != self.key:
                answer = {"ok": False, "error": "wrong key"}
            elif msg.get("cmd") == "capture":
                self.capture(msg["kind"], msg.get("spec"), msg.get("host"), msg["path"], msg.get("flags") or ())
                answer = {"ok": True}
            elif msg.get("cmd") == "release":
                self.release(msg["path"])
                answer = {"ok": True}
            elif msg.get("cmd") == "muted":  # рабочий выключил (command) или вернул (None) микрофон
                with self.lock:
                    if msg.get("command"):
                        self.muted[msg["mic"]] = msg["command"]
                    else:
                        self.muted.pop(msg["mic"], None)
                answer = {"ok": True}
            elif msg.get("cmd") == "leaving":  # рабочий закрыл приём запросов и доигрывает принятое
                self.leaving.set()
                answer = {"ok": True}
            elif msg.get("cmd") == "stop":  # bormo serve --stop, когда рабочий не отвечает
                self.leaving.set()
                self.halt.set()  # рабочего убивает цикл run: здесь он мог ещё не запуститься
                answer = {"ok": True}
            elif msg.get("cmd") == "captures":
                answer = {"ok": True, "value": self.listing()}
            elif msg.get("cmd") == "ping":
                answer = {"ok": True, "pid": os.getpid(), "restarts": len(self.restarts)}
            else:
                answer = {"ok": False, "error": "unknown command"}
            conn.sendall((json.dumps(answer) + "\n").encode())
        except (OSError, ValueError):
            pass
        finally:
            conn.close()

    # --- рабочий процесс ----------------------------------------------------

    def _start_worker(self):
        # рабочий узнаёт себя по метке, а не по pid: в Windows python.exe окружения uv -
        # запускатель, настоящий python - его дочерний процесс со своим pid
        self.worker_id = secrets.token_hex(8)
        env = {**self.env, "BORMO_SUPERVISOR": f"{self.port}:{self.key}", WORKER_ID: self.worker_id}
        self.worker = subprocess.Popen(self.worker_cmd, stdin=subprocess.PIPE, env=env, **NO_WINDOW)
        self.started = time.time()

    def _worker_answers(self):
        """Рабочий отвечает на ping по адресу из своего server.json."""
        try:
            info = json.loads(self.info_path.read_text(encoding="utf-8"))
            if info.get("worker") != self.worker_id:
                return time.time() - self.started < START_S  # ещё загружается
            with socket.create_connection(("127.0.0.1", info["port"]), timeout=5) as conn:
                conn.sendall((json.dumps({"cmd": "ping", "key": info["key"]}) + "\n").encode())
                return b'"ok": true' in conn.recv(4096)
        except (OSError, ValueError, KeyError):
            return time.time() - self.started < START_S

    def run(self):
        threading.Thread(target=self._serve_control, daemon=True).start()
        self._start_worker()
        fails = 0
        try:
            while True:
                try:
                    code = self.worker.wait(PING_S)
                except subprocess.TimeoutExpired:
                    if self.halt.is_set():
                        kill_tree(self.worker)
                    elif self.leaving.is_set():
                        # на ping он уже не ответит: убитый как зависший, он оборвал бы ответ на
                        # полуслове, а перезапуск вернул бы только что остановленный процесс
                        continue
                    else:
                        fails = 0 if self._worker_answers() else fails + 1
                        if fails < PING_FAILS:
                            continue
                        print("# сторож: рабочий процесс не отвечает, перезапускаю", file=sys.stderr, flush=True)
                        kill_tree(self.worker)
                    code = self.worker.wait()
                self.worker.stdin.close()
                self.unmute_all()
                if code == 0 or self.leaving.is_set():
                    return 0  # вышел сам (простой, --stop) или остановлен через сторожа
                now = time.time()
                self.restarts = [t for t in self.restarts if now - t < RESTART_WINDOW_S] + [now]
                if len(self.restarts) > MAX_RESTARTS:
                    print(f"# сторож: рабочий процесс падает снова и снова (код {code}), выхожу",
                          file=sys.stderr, flush=True)
                    return 1
                print(f"# сторож: рабочий процесс упал (код {code}), перезапускаю", file=sys.stderr, flush=True)
                fails = 0
                self._start_worker()
        finally:
            self.stopping.set()
            self.sock.close()
            if self.worker and self.worker.poll() is None:
                kill_tree(self.worker)
                self.worker.wait()
            if self.worker and not self.worker.stdin.closed:
                self.worker.stdin.close()
            self.unmute_all()
            self.release_all()


def _capture_cmd(kind, spec, host, path, flags=()):
    cmd = programs.python("bormotograf.service.capture", kind, path)
    if spec:
        cmd += ["--spec", spec]
    if host:
        cmd += ["--ssh", host]
    if "raw" in flags:
        cmd += ["--raw"]
    return cmd


def kill_tree(proc):
    """Убить процесс с потомками: в Windows python.exe окружения - запускатель настоящего."""
    if sys.platform == "win32":
        subprocess.run([str(programs.system32("taskkill.exe")), "/T", "/F", "/PID", str(proc.pid)], capture_output=True,
                       check=False, **NO_WINDOW)
    else:
        proc.kill()


def _close(proc):
    try:
        proc.stdin.close()
        proc.wait(5)
    except (OSError, subprocess.TimeoutExpired):
        kill_tree(proc)


# --- клиент для рабочего процесса ------------------------------------------


def address():
    """(порт, ключ) сторожа или None - рабочий запущен без сторожа."""
    value = os.environ.get("BORMO_SUPERVISOR")
    if not value:
        return None
    port, key = value.split(":", 1)
    return int(port), key


def call(message, timeout=10):
    port, key = address()
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as conn:
        conn.sendall((json.dumps({**message, "key": key}) + "\n").encode())
        data = b""
        while not data.endswith(b"\n"):
            chunk = conn.recv(65536)
            if not chunk:
                break
            data += chunk
    answer = json.loads(data or b"{}")
    if not answer.get("ok"):
        raise OSError(answer.get("error") or "сторож не ответил")
    return answer.get("value")


def watch_stdin():
    """В рабочем процессе: закрыт stdin - сторожа нет, выйти (захваты закроет он сам)."""
    def run():
        try:
            sys.stdin.read()
        except (OSError, ValueError):
            pass
        os._exit(3)

    threading.Thread(target=run, daemon=True).start()


JOURNAL_FRESH_S = 60  # живой захват пишет в журнал каждые 30 мс


def journal_alive(path):
    """Журнал пишет живой процесс захвата - возможно, другого экземпляра bormo (свой BORMO_MODELS,
    serve --foreground): такой журнал не трогать. Остальные - остатки прошлых запусков.

    Живой - если в каталог недавно писали и процесс захвата (pid из info.json) существует;
    без info.json (устройство ещё открывается) - по одной свежести.
    """
    from ..core import models

    try:
        newest = max([path.stat().st_mtime, *(f.stat().st_mtime for f in path.iterdir())])
    except OSError:
        return False
    if time.time() - newest > JOURNAL_FRESH_S:
        return False
    try:
        pid = json.loads((path / "info.json").read_text(encoding="utf-8")).get("pid")
    except (OSError, ValueError):
        return True
    return bool(pid) and models.pid_alive(pid)


def main():
    if sys.platform == "win32":  # журнал server.log - в UTF-8, а не \u-последовательностями
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    from ..core import models
    from ..system import mute

    if mute.restore_all():  # прошлый запуск упал целиком, не вернув микрофон
        print("# сторож: вернула микрофон (включила или прежнюю громкость), оставшийся после сбоя",
              file=sys.stderr, flush=True)
    stale = [path for path in models.journals().iterdir() if not journal_alive(path)]
    for path in stale:
        models.remove_tree(path, wait_s=1)
    if stale:
        print(f"# сторож: удалила журналы звука прошлых запусков: {len(stale)}", file=sys.stderr, flush=True)

    idle = sys.argv[1:]  # --idle N - рабочему процессу
    cmd = programs.python("bormotograf.cli", "serve", "--foreground", *idle)
    sup = Supervisor(cmd, models.home() / "server.json")
    own = models.home() / "supervisor.json"
    models.write_json(own, {"pid": os.getpid(), "port": sup.port, "key": sup.key}, private=True)
    try:
        return sup.run()
    finally:
        try:  # свой файл, а не нового сторожа, запущенного следом
            if json.loads(own.read_text(encoding="utf-8")).get("pid") == os.getpid():
                own.unlink()
        except (OSError, ValueError):
            pass


if __name__ == "__main__":
    sys.exit(main())
