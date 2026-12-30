"""Сервер для тестов загрузки: файлы по адресу /ИМЯ и репозиторий Hugging Face org/model."""

import hashlib
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from urllib.parse import quote, unquote

REPO, REVISION = "org/model", "c0ffee"
LFS_FROM = 10  # файл не меньше стольких байт - в LFS, с sha256


def git_sha1(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def digest(data):
    """Сумма файла, как её называет Hugging Face; она же - имя файла в blobs."""
    return hashlib.sha256(data).hexdigest() if len(data) >= LFS_FROM else git_sha1(data)


class HubServer:
    """files - путь: содержимое. Неисправности:

    * cut - столько первых ответов с телом обрываются на середине;
    * hang - ответ останавливается на середине, пока сервер не закроют;
    * plain - зеркало без сумм и размеров в списке файлов: они только в заголовках;
    * broken - отдаёт не то, что обещала сумма;
    * failing - столько первых ответов с телом - 503.

    requests - пути запросов содержимого, ranges - их Range, tokens - ключи доступа в запросах к зеркалу.
    """

    def __init__(self, files, cut=0, hang=False, plain=False, broken=False, failing=0):
        self.files = files
        self.cut, self.hang, self.plain, self.broken, self.failing = cut, hang, plain, broken, failing
        self.requests, self.ranges, self.tokens = [], [], []
        self.lock = threading.Lock()
        self.closed = threading.Event()

    def __enter__(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.answer(self, body=True)

            def do_HEAD(self):
                outer.answer(self, body=False)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        # запросы - прямо сюда, а не через прокси машины
        self.environment = mock.patch.dict(os.environ, {"HF_ENDPOINT": self.url, "NO_PROXY": "127.0.0.1",
                                                        "no_proxy": "127.0.0.1"})
        self.environment.start()
        return self

    def __exit__(self, *exc):
        self.environment.stop()
        self.closed.set()
        self.server.shutdown()
        self.server.server_close()

    def answer(self, request, body):
        path = unquote(request.path.split("?")[0]).lstrip("/")
        resolve = f"{REPO}/resolve/{REVISION}/"
        if path.startswith(("api/", resolve)):
            self.tokens.append(request.headers.get("Authorization"))
        if path == f"api/models/{REPO}/revision/{REVISION}":
            return self.send(request, 200, json.dumps({"siblings": self.siblings()}).encode(), body)
        if path.startswith(resolve):
            name = path[len(resolve):]
            if name not in self.files:
                return self.send(request, 404, b"", body)
            data = self.files[name]
            # как у Hugging Face: сумма - в ответе с перенаправлением, содержимое - по другому адресу
            return self.send(request, 302, b"", body, {
                "Location": f"/{quote(name)}", "X-Linked-Etag": f'"{digest(data)}"', "X-Linked-Size": str(len(data))})
        if path not in self.files:
            return self.send(request, 404, b"", body)
        with self.lock:
            self.requests.append(path)
            self.ranges.append(request.headers.get("Range"))
            failing, self.failing = self.failing > 0, self.failing - 1
            cut, self.cut = self.cut > 0, self.cut - 1
        if failing:
            return self.send(request, 503, b"", body)
        data = self.files[path]
        if self.broken:
            data = bytes(len(data))
        return self.send(request, 200, data, body, {}, cut)

    def siblings(self):
        found = []
        for name, data in self.files.items():
            item = {"rfilename": name}
            if not self.plain:
                item.update(size=len(data), blobId=git_sha1(data))
                if len(data) >= LFS_FROM:
                    item["lfs"] = {"sha256": digest(data), "size": len(data), "pointerSize": 1}
            found.append(item)
        return found

    def send(self, request, status, data, body, headers=None, cut=False):
        wanted = re.fullmatch(r"bytes=(\d+)-", request.headers.get("Range") or "")
        if status == 200 and wanted:
            start = int(wanted[1])
            status, headers = 206, {**(headers or {}), "Content-Range": f"bytes {start}-{len(data) - 1}/{len(data)}"}
            data = data[start:]
        request.send_response(status)
        for name, value in {**(headers or {}), "Content-Length": str(len(data))}.items():
            request.send_header(name, value)
        request.end_headers()
        if not body:
            return
        stop = cut or self.hang and status in (200, 206) and "api/" not in request.path
        request.wfile.write(data[:len(data) // 2] if stop else data)
        if stop and not cut:
            request.wfile.flush()
            self.closed.wait()
