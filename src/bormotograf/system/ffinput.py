"""Звук bormo - на вход ffmpeg так, чтобы его не получил другой пользователь машины.

В Linux и macOS - сокет Unix в каталоге с правами 0700. В ffmpeg для Windows таких сокетов нет:
там порт на 127.0.0.1, а подключившийся процесс должен быть этого же пользователя.
"""

import contextlib
import os
import shutil
import socket
import sys
import tempfile

WINDOWS = sys.platform == "win32"


class Listener:
    """Ждёт одного подключения ffmpeg; url - что дать ему в -i."""

    def __init__(self):
        self.folder = None
        if WINDOWS:
            self.server = socket.create_server(("127.0.0.1", 0))
            self.port = self.server.getsockname()[1]
            self.url = f"tcp://127.0.0.1:{self.port}"
            return
        self.folder = tempfile.mkdtemp(prefix="bormo-")  # права 0700
        address = os.path.join(self.folder, "sound")
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(address)
        self.server.listen(1)
        self.url = f"unix://{address}"

    def accept(self):
        while True:
            conn, peer = self.server.accept()
            if not WINDOWS or is_own(peer[1], self.port):
                return conn
            conn.close()
            print("# к звуку записи пытался подключиться чужой процесс, отказано", file=sys.stderr, flush=True)

    def close(self):
        self.server.close()
        if self.folder:
            shutil.rmtree(self.folder, ignore_errors=True)


def is_own(port, server_port):
    """Windows: соединение с порта port на server_port открыл процесс этого пользователя."""
    pid = _connection_pid(port, server_port)
    return pid is not None and _user_sid(pid) == _user_sid(os.getpid()) is not None


def _connection_pid(port, server_port):
    import ctypes
    from ctypes import wintypes

    class Row(ctypes.Structure):  # MIB_TCPROW_OWNER_PID
        _fields_ = [(name, wintypes.DWORD) for name in
                    ("state", "local_addr", "local_port", "remote_addr", "remote_port", "pid")]

    owner_pid_all, insufficient_buffer = 5, 122
    table_of = ctypes.windll.iphlpapi.GetExtendedTcpTable
    size = wintypes.DWORD(0)
    code, buffer = insufficient_buffer, None
    while code == insufficient_buffer:  # соединения появляются и между двумя вызовами
        buffer = ctypes.create_string_buffer(max(size.value, 4))
        code = table_of(buffer, ctypes.byref(size), False, socket.AF_INET, owner_pid_all, 0)
    if code:
        return None
    count = wintypes.DWORD.from_buffer(buffer).value
    rows = (Row * count).from_buffer(buffer, ctypes.sizeof(wintypes.DWORD))
    ends = (port, server_port)
    return next((row.pid for row in rows
                 if (socket.ntohs(row.local_port & 0xFFFF), socket.ntohs(row.remote_port & 0xFFFF)) == ends), None)


def _user_sid(pid):
    """SID пользователя процесса, байты; None - не узнать: чужой процесс без прав администратора не открыть."""
    import ctypes
    from ctypes import wintypes

    query_limited, token_query, token_user = 0x1000, 0x0008, 1
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                           ctypes.POINTER(wintypes.DWORD)]
    advapi.GetLengthSid.argtypes = [ctypes.c_void_p]
    with contextlib.ExitStack() as opened:
        process = kernel.OpenProcess(query_limited, False, pid)
        if not process:
            return None
        opened.callback(kernel.CloseHandle, process)
        token = wintypes.HANDLE()
        if not advapi.OpenProcessToken(process, token_query, ctypes.byref(token)):
            return None
        opened.callback(kernel.CloseHandle, token)
        size = wintypes.DWORD()
        advapi.GetTokenInformation(token, token_user, None, 0, ctypes.byref(size))
        buffer = ctypes.create_string_buffer(size.value)
        if not advapi.GetTokenInformation(token, token_user, buffer, size, ctypes.byref(size)):
            return None
        sid = ctypes.c_void_p.from_buffer(buffer)  # TOKEN_USER начинается с указателя на SID
        return ctypes.string_at(sid, advapi.GetLengthSid(sid))
