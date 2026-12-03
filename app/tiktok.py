"""Отправка роликов в черновики TikTok через официальный Content Posting API (Upload → inbox).

Ролик приходит в TikTok уведомлением во «Входящие»; публикуешь его сам из приложения TikTok
(добавляешь звук, описание и жмёшь «Опубликовать»). Черновики идут на тот аккаунт, которым ты вошёл
в программе — можно войти вторым аккаунтом, а не основным.

Ограничение TikTok: не больше 5 неопубликованных загрузок за 24 часа, поэтому ролики идут через очередь.
"""
import hashlib
import json
import os
import secrets
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

from util import WORK, load_config, log, save_config

AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
API = "https://open.tiktokapis.com/v2/"
SCOPES = "user.info.basic,video.upload"
QUEUE = os.path.join(WORK, "tiktok_queue.json")
_lock = threading.Lock()


# ---------------- вход ----------------

class _Catcher(BaseHTTPRequestHandler):
    result = {}

    def log_message(self, *a):
        pass

    def do_GET(self):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        _Catcher.result = {k: v[0] for k, v in q.items()}
        ok = "code" in _Catcher.result
        body = ("<html><body style='background:#111113;color:#ededef;font:20px sans-serif;display:grid;place-items:center;height:90vh'>"
                + ("✅ Готово! Вернись в StreamClipper — это окно можно закрыть." if ok else
                   "❌ Вход не удался: " + _Catcher.result.get("error_description", _Catcher.result.get("error", "")))
                + "</body></html>").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def start_login(client_key):
    """Готовит вход: поднимает приёмник на 127.0.0.1 и возвращает ссылку авторизации."""
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = hashlib.sha256(verifier.encode()).hexdigest()  # TikTok для десктопа ждёт hex SHA-256
    state = secrets.token_urlsafe(16)
    srv = HTTPServer(("127.0.0.1", 0), _Catcher)
    port = srv.server_address[1]
    redirect = f"http://127.0.0.1:{port}/callback/"
    _Catcher.result = {}
    params = {"client_key": client_key, "scope": SCOPES, "response_type": "code", "redirect_uri": redirect,
              "state": state, "code_challenge": challenge, "code_challenge_method": "S256"}
    url = AUTH_URL + "?" + urllib.parse.urlencode(params)
    return {"url": url, "server": srv, "verifier": verifier, "state": state, "redirect": redirect}


def finish_login(sess, client_key, client_secret, timeout=300):
    """Ждёт, пока пользователь войдёт, и меняет код на токены."""
    import requests
    srv = sess["server"]
    srv.timeout = 2
    end = time.time() + timeout
    try:
        while time.time() < end and not _Catcher.result:
            srv.handle_request()
    finally:
        srv.server_close()
    res = _Catcher.result
    if not res:
        return {"ok": False, "error": "Вход не завершён за 5 минут"}
    if res.get("state") != sess["state"]:
        return {"ok": False, "error": "Ответ TikTok не прошёл проверку безопасности, попробуй ещё раз"}
    if "code" not in res:
        return {"ok": False, "error": res.get("error_description") or res.get("error") or "TikTok отклонил вход"}
    r = requests.post(TOKEN_URL, timeout=20, headers={"Content-Type": "application/x-www-form-urlencoded"},
                      data={"client_key": client_key, "client_secret": client_secret, "code": res["code"],
                            "grant_type": "authorization_code", "redirect_uri": sess["redirect"],
                            "code_verifier": sess["verifier"]})
    data = r.json()
    if "access_token" not in data:
        return {"ok": False, "error": data.get("error_description") or data.get("error") or f"HTTP {r.status_code}"}
    _store(data)
    name = whoami() or "аккаунт TikTok"
    save_config({"tiktok_user": name})
    if "video.upload" not in (data.get("scope") or res.get("scopes") or ""):
        return {"ok": False, "error": "Вход прошёл, но TikTok не выдал право на загрузку видео (video.upload). "
                                      "Проверь, что в приложении на developers.tiktok.com добавлен Content Posting API "
                                      "и оно одобрено (или этот аккаунт добавлен в Sandbox как target user)."}
    return {"ok": True, "user": name}


def _store(data):
    save_config({"tiktok_access_token": data["access_token"],
                 "tiktok_refresh_token": data.get("refresh_token", ""),
                 "tiktok_expires_at": int(time.time()) + int(data.get("expires_in", 86400)) - 120,
                 "tiktok_open_id": data.get("open_id", "")})


def _token():
    import requests
    cfg = load_config()
    tok = cfg.get("tiktok_access_token")
    if not tok:
        raise RuntimeError("Не выполнен вход в TikTok (Настройки → Черновики TikTok)")
    if time.time() < int(cfg.get("tiktok_expires_at") or 0):
        return tok
    r = requests.post(TOKEN_URL, timeout=20, headers={"Content-Type": "application/x-www-form-urlencoded"},
                      data={"client_key": cfg.get("tiktok_client_key"), "client_secret": cfg.get("tiktok_client_secret"),
                            "grant_type": "refresh_token", "refresh_token": cfg.get("tiktok_refresh_token")})
    data = r.json()
    if "access_token" not in data:
        raise RuntimeError("Вход в TikTok устарел — войди заново в Настройках")
    _store(data)
    return data["access_token"]


def whoami():
    import requests
    try:
        r = requests.get(API + "user/info/", params={"fields": "open_id,display_name"}, timeout=15,
                         headers={"Authorization": "Bearer " + _token()})
        return ((r.json().get("data") or {}).get("user") or {}).get("display_name")
    except Exception:
        return None


def logout():
    save_config({"tiktok_access_token": "", "tiktok_refresh_token": "", "tiktok_expires_at": 0,
                 "tiktok_open_id": "", "tiktok_user": ""})


# ---------------- загрузка ----------------

def upload_draft(path):
    """Отправляет ролик во «Входящие» TikTok как черновик. Возвращает publish_id."""
    import requests
    size = os.path.getsize(path)
    MB = 1024 * 1024
    if size <= 64 * MB:
        chunk, count = size, 1
    else:
        chunk = 10 * MB
        count = size // chunk  # последний кусок забирает остаток
    tok = _token()
    r = requests.post(API + "post/publish/inbox/video/init/", timeout=30,
                      headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json; charset=UTF-8"},
                      data=json.dumps({"source_info": {"source": "FILE_UPLOAD", "video_size": size,
                                                       "chunk_size": chunk, "total_chunk_count": count}}))
    data = r.json()
    err = (data.get("error") or {})
    if err.get("code") not in (None, "ok"):
        if err.get("code") == "spam_risk_too_many_pending_share":
            raise PendingLimit("В TikTok уже 5 неопубликованных черновиков за сутки — опубликуй их или подожди")
        raise RuntimeError(err.get("message") or err.get("code"))
    url = data["data"]["upload_url"]
    pid = data["data"]["publish_id"]
    with open(path, "rb") as f:
        for i in range(count):
            start = i * chunk
            end = size - 1 if i == count - 1 else start + chunk - 1
            f.seek(start)
            body = f.read(end - start + 1)
            up = requests.put(url, data=body, timeout=600, headers={
                "Content-Type": "video/mp4", "Content-Length": str(len(body)),
                "Content-Range": f"bytes {start}-{end}/{size}"})
            if up.status_code not in (200, 201, 206):
                raise RuntimeError(f"Загрузка куска {i + 1}/{count}: HTTP {up.status_code}")
    log(f"TikTok: {os.path.basename(path)} отправлен в черновики")
    return pid


class PendingLimit(Exception):
    pass


# ---------------- очередь (чтобы не упираться в лимит и не выкладывать всё разом) ----------------

def _load_q():
    try:
        with open(QUEUE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"items": [], "sent": []}


def _save_q(q):
    os.makedirs(WORK, exist_ok=True)
    with open(QUEUE, "w", encoding="utf-8") as f:
        json.dump(q, f, ensure_ascii=False, indent=1)


def enqueue(paths, front=False):
    with _lock:
        q = _load_q()
        have = {i["path"] for i in q["items"]}
        new = [{"path": p, "added": time.time()} for p in paths if p not in have]
        q["items"] = (new + q["items"]) if front else (q["items"] + new)
        _save_q(q)
    return len(new)


def status():
    q = _load_q()
    day = time.time() - 86400
    sent = [s for s in q["sent"] if s["t"] > day]
    return {"queued": len(q["items"]), "sent_24h": len(sent), "next": q["items"][0]["path"] if q["items"] else None}


def tick(cfg, ignore_gap=False):
    """Вызывается раз в несколько минут: отправляет следующий ролик, если можно."""
    if not (cfg.get("tiktok_access_token") and cfg.get("tiktok_enabled")):
        return None
    with _lock:
        q = _load_q()
        if not q["items"]:
            return None
        day = time.time() - 86400
        q["sent"] = [s for s in q["sent"] if s["t"] > day]
        per_day = max(1, min(5, int(cfg.get("tiktok_per_day", 3))))
        gap = float(cfg.get("tiktok_gap_hours", 2)) * 3600
        if len(q["sent"]) >= per_day:
            return None
        if not ignore_gap and q["sent"] and time.time() - max(s["t"] for s in q["sent"]) < gap:
            return None
        item = q["items"][0]
        if not os.path.exists(item["path"]):
            q["items"].pop(0)
            _save_q(q)
            return None
        try:
            upload_draft(item["path"])
        except PendingLimit as e:
            log("TikTok: " + str(e))
            q["sent"].append({"t": time.time(), "path": None})  # подождём, как будто отправили
            _save_q(q)
            return None
        q["items"].pop(0)
        q["sent"].append({"t": time.time(), "path": item["path"]})
        _save_q(q)
        return item["path"]
