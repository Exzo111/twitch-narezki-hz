"""Маленький локальный сервер, чтобы окно программы могло проигрывать видео (с перемоткой).
Работает только на этом компьютере (127.0.0.1) и отдаёт файлы только из папок роликов и фонов."""
import os
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from util import BACKGROUNDS, OUTPUT, WORK

_SERVER = None
ROOTS = [os.path.abspath(OUTPUT), os.path.abspath(BACKGROUNDS)]
TYPES = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm",
         ".mkv": "video/x-matroska", ".jpg": "image/jpeg", ".png": "image/png"}


class _H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        path = urllib.parse.unquote(urllib.parse.urlparse(self.path).path)
        if not path.startswith("/f/"):
            return self.send_error(404)
        raw = path[3:]
        if os.name != "nt":
            raw = "/" + raw
        full = os.path.abspath(raw)
        if not any(full.startswith(r + os.sep) for r in ROOTS) or not os.path.isfile(full):
            return self.send_error(404)
        size = os.path.getsize(full)
        start, end = 0, size - 1
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            try:
                if a:
                    start = int(a)
                    end = int(b) if b else size - 1
                else:
                    start = size - int(b)
            except ValueError:
                pass
            end = min(end, size - 1)
            if start < 0 or start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                return self.end_headers()
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", TYPES.get(os.path.splitext(full)[1].lower(), "application/octet-stream"))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        try:
            pos = start
            while pos <= end:
                # открываем на каждый кусок: пока плеер на паузе, файл не занят и его можно заменить или удалить (в Windows иначе ошибка)
                with open(full, "rb") as f:
                    if os.path.getsize(full) != size:
                        break
                    f.seek(pos)
                    chunk = f.read(min(1 << 20, end - pos + 1))
                if not chunk:
                    break
                self.wfile.write(chunk)
                pos += len(chunk)
        except OSError:
            pass


def start():
    global _SERVER
    if _SERVER is None:
        _SERVER = ThreadingHTTPServer(("127.0.0.1", 0), _H)
        _SERVER.daemon_threads = True
        threading.Thread(target=_SERVER.serve_forever, daemon=True).start()
    return _SERVER.server_address[1]


def url(path, bust=None):
    port = start()
    p = urllib.parse.quote(os.path.abspath(path).replace("\\", "/"))
    if not p.startswith("/"):
        p = "/" + p
    return f"http://127.0.0.1:{port}/f{p}" + (f"?v={bust}" if bust else "")
