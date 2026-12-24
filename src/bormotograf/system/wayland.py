"""Экран в сеансе Wayland: портал рабочего стола и PipeWire.

В Wayland программа не может сама снять экран (x11grab там видит пустоту):
экран отдаёт портал рабочего стола (xdg-desktop-portal, ScreenCast) после
того, как пользователь выбрал экраны в окне системы. Портал отвечает потоками
PipeWire, их кадры читает GStreamer (`pipewiresrc`): в ffmpeg захвата PipeWire
нет. Кадры идут в ffmpeg через именованный канал в формате y4m, дальше - как
у x11grab.

Окно выбора появляется в первый раз; портал отдаёт ключ (restore_token), с
ним следующая запись берёт те же экраны без вопросов - ключ хранится в
настройках записи.
"""

import os
import shutil
import subprocess
from pathlib import Path

PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
SCREENCAST = "org.freedesktop.portal.ScreenCast"
REQUEST = "org.freedesktop.portal.Request"
MONITOR = 1  # типы источников: 1 - экраны, 2 - окна
CURSOR_EMBEDDED = 2  # курсор - в кадре
PERSIST_UNTIL_REVOKED = 2  # ключ живёт, пока пользователь не отзовёт разрешение
ANSWER_TIMEOUT_S = 300  # окно выбора экранов ждёт человека
GST_PACKAGES = ("нужен GStreamer с PipeWire: пакеты gstreamer1.0-tools и gstreamer1.0-pipewire "
                "(Debian, Ubuntu), gstreamer и gst-plugin-pipewire (Arch), gstreamer1-plugins-base-tools "
                "и pipewire-gstreamer (Fedora)")


def session():
    """Сеанс Wayland: экран - только через портал."""
    return os.environ.get("XDG_SESSION_TYPE") == "wayland" or (
        bool(os.environ.get("WAYLAND_DISPLAY")) and not os.environ.get("DISPLAY"))


def problem():
    """Чего не хватает для записи экрана в Wayland, None - всё есть."""
    try:
        import jeepney  # noqa: F401
    except ImportError:
        return "нет библиотеки jeepney: переустановите bormo"
    if not shutil.which("gst-launch-1.0"):
        return GST_PACKAGES
    try:
        found = subprocess.run(["gst-inspect-1.0", "pipewiresrc"], capture_output=True, timeout=20, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        found = False
    return None if found else GST_PACKAGES


class PortalError(Exception):
    pass


class Portal:
    """Сеанс ScreenCast портала: экраны, выбранные пользователем, и дескриптор PipeWire.

    Соединение с D-Bus держится всю запись: закрыл - портал закрыл и потоки.
    """

    def __init__(self):
        from jeepney.io.blocking import open_dbus_connection

        try:
            self.conn = open_dbus_connection(bus="SESSION", enable_fds=True)
        except Exception as e:  # нет сеансовой шины: не графический сеанс
            raise PortalError(f"нет сеансовой шины D-Bus: {e}") from e
        self.sender = self.conn.unique_name.lstrip(":").replace(".", "_")
        self.counter = 0
        self.session = None
        self.streams = []  # [(node_id, ширина, высота, x, y)]
        self.token = None
        self.fd = None

    def _call(self, method, signature, *args):
        from jeepney import DBusAddress, new_method_call

        address = DBusAddress(PORTAL_PATH, bus_name=PORTAL, interface=SCREENCAST)
        reply = self.conn.send_and_get_reply(new_method_call(address, method, signature, args), timeout=30)
        if reply.header.message_type.name == "error":
            raise PortalError(f"{method}: {reply.body[0] if reply.body else reply.header}")
        return reply.body

    def _request(self, method, signature, *args, options, timeout=30):
        """Вызов с ответом через сигнал Request.Response: портал отвечает, когда всё готово."""
        from jeepney import MatchRule
        from jeepney.bus_messages import message_bus
        from jeepney.io.blocking import Proxy

        self.counter += 1
        token = f"bormo{os.getpid()}_{self.counter}"
        path = f"{PORTAL_PATH}/request/{self.sender}/{token}"
        rule = MatchRule(type="signal", interface=REQUEST, member="Response", path=path)
        Proxy(message_bus, self.conn).AddMatch(rule)
        with self.conn.filter(rule) as queue:
            self._call(method, signature, *args, {**options, "handle_token": ("s", token)})
            try:
                response = self.conn.recv_until_filtered(queue, timeout=timeout)
            except TimeoutError as e:
                raise PortalError("портал не ответил: окно выбора экранов осталось без ответа") from e
        code, results = response.body
        if code == 1:
            raise PortalError("выбор экранов отменён")
        if code:
            raise PortalError(f"портал отказал ({method}, код {code})")
        return results

    def open(self, token=None):
        """Сеанс, выбор экранов (с ключом - без окна) и поток PipeWire."""
        results = self._request("CreateSession", "a{sv}", options={
            "session_handle_token": ("s", f"bormo{os.getpid()}")})
        self.session = results["session_handle"][1]
        select = {"types": ("u", MONITOR), "multiple": ("b", True), "persist_mode": ("u", PERSIST_UNTIL_REVOKED)}
        if CURSOR_EMBEDDED & self._cursor_modes():
            select["cursor_mode"] = ("u", CURSOR_EMBEDDED)
        if token:
            select["restore_token"] = ("s", token)
        self._request("SelectSources", "oa{sv}", self.session, options=select)
        results = self._request("Start", "osa{sv}", self.session, "", options={}, timeout=ANSWER_TIMEOUT_S)
        for node, props in results.get("streams", ("", []))[1]:
            w, h = props.get("size", ("", (0, 0)))[1]
            x, y = props.get("position", ("", (0, 0)))[1]
            self.streams.append((node, w, h, x, y))
        if not self.streams:
            raise PortalError("портал не дал ни одного экрана")
        self.token = results.get("restore_token", ("", None))[1]
        (fd,) = self._call("OpenPipeWireRemote", "oa{sv}", self.session, {})
        self.fd = fd.to_raw_fd()
        return self

    def _cursor_modes(self):
        from jeepney import DBusAddress, Properties

        try:
            reply = self.conn.send_and_get_reply(
                Properties(DBusAddress(PORTAL_PATH, bus_name=PORTAL, interface=SCREENCAST)).get(
                    "AvailableCursorModes"), timeout=10)
            return reply.body[0][1]
        except Exception:  # noqa: BLE001 - старый портал: курсор как получится
            return 0

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        if self.session:
            from jeepney import DBusAddress, new_method_call

            try:
                self.conn.send(new_method_call(DBusAddress(self.session, bus_name=PORTAL,
                                                           interface="org.freedesktop.portal.Session"), "Close"))
            except OSError:
                pass
            self.session = None
        self.conn.close()


def grabber(fd, node, fps, fifo):
    """GStreamer: кадры потока node в fifo в формате y4m, fps кадров в секунду.

    keepalive-time: при неподвижном экране PipeWire кадров не шлёт, pipewiresrc
    повторяет последний - видео не замирает и звук не уходит вперёд.
    Своя сессия: Ctrl+C терминала получает ffmpeg и дописывает файл, а GStreamer
    bormo останавливает после него - иначе он вышел бы первым посреди записи.
    """
    pipeline = (f"pipewiresrc fd={fd} path={node} do-timestamp=true keepalive-time={max(1, 1000 // fps)} "
                f"! videoconvert ! videorate ! video/x-raw,format=I420,framerate={fps}/1 "
                f"! y4menc ! filesink location={fifo}")
    return subprocess.Popen(["gst-launch-1.0", "-q", *pipeline.split()], pass_fds=(fd,),
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, start_new_session=True)


def fifo(folder, index):
    path = Path(folder) / f"screen{index}.y4m"
    os.mkfifo(path)
    return path
