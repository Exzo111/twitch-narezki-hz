"""«Сообщить о проблеме»: текст, скриншоты и хвост лога уходят создателю в Telegram через общий сервер (relay/worker.js, /report)."""
import base64
import os
import platform
import re
import time

import notify
from util import WORK, encoder, load_config

LOG_TAIL = 150_000


def clean(text, cfg):
    """Убирает из лога всё личное: ключи, коды, имя пользователя Windows и хвосты ссылок (в них бывают пропуска)."""
    secrets = [v for k, v in cfg.items() if isinstance(v, str) and len(v) > 5 and re.search("token|secret|code|key|client_id", k)]
    secrets += [str(v) for v in (cfg.get("ai_keys") or {}).values() if len(str(v)) > 5]
    for v in secrets:
        if v:
            text = text.replace(v, "<скрыто>")
    text = notify.hide_token(text)
    text = re.sub(r"SC-[A-Z0-9]{4}-[A-Z0-9]{4}", "SC-<код>", text)
    text = re.sub(r"\b(?:sk|xai|gsk|AIza|AQ)[-_.]?[\w-]{16,}", "<ключ>", text)
    text = re.sub(r"(https?://[^\s?'\"]+)\?[^\s'\"]+", r"\1?…", text)
    return re.sub(r"(?i)([\\/]+(?:users|home)[\\/]+)[^\\/\r\n]+", r"\1<имя>", text)


def info(version):
    try:
        enc = encoder()
    except Exception:
        enc = "?"
    return f"версия {version} · {platform.system()} {platform.release()} ({platform.version()}) · видео: {enc}"


def log_tail(cfg):
    out = []
    for name in ("app.log", "crash.txt", "hang.txt"):
        try:
            with open(os.path.join(WORK, name), "rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - (LOG_TAIL if name == "app.log" else 20_000)))
                out.append(f"===== {name}\n" + f.read().decode("utf-8", "replace"))
        except OSError:
            pass
    return clean("\n\n".join(out), cfg)


def client_id():
    """Случайный номер этой копии программы: по нему бот понимает, кому передать ответ. Лежит вне папки программы, чтобы не уехал друзьям."""
    import secrets
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
    path = os.path.join(base, "StreamClipper", "support_id.txt")
    try:
        with open(path, encoding="utf-8") as f:
            v = f.read().strip()
        if re.fullmatch(r"[a-f0-9]{32}", v):
            return v
    except OSError:
        pass
    v = secrets.token_hex(16)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(v)
    return v


def _file(cfg, data, item):
    """Один файл; Telegram просит подождать — ждём и повторяем."""
    for k in range(6):
        try:
            notify._relay(cfg, "/report/file", "POST", timeout=180, data=data, files={"file": item})
            return True
        except Exception as e:
            if k == 5 or "не найдено" in str(e):
                return False
            time.sleep(3 + 5 * k)


def send(text, shots, with_log, version, step=None):
    """shots — картинки data:image/jpeg;base64,… Возвращает {"ok", "error", "lost", "bot"}; bot — ссылка, если человек ещё не открыл бота."""
    cfg = load_config()
    text = (text or "").strip()
    if not text:
        return {"ok": False, "error": "Напиши пару слов о том, что случилось"}
    if notify.mode(cfg) != "relay":
        cfg["telegram_code"] = ""
    me = client_id()
    files = [(f"shot{i}.jpg", base64.b64decode(s.split(",", 1)[1]), "image/jpeg") for i, s in enumerate(shots or [], 1)]
    if len(text) > 12000:  # очень длинный текст удобнее читать файлом
        files.insert(0, ("message.txt", text.encode("utf-8"), "text/plain"))
        text = text[:3000] + "\n\n… весь текст в файле message.txt"
    if with_log:
        files.append(("log.txt", log_tail(cfg).encode("utf-8"), "text/plain"))
    try:
        r = notify._relay(cfg, "/report", "POST", timeout=60, files={
            "client": (None, me), "text": (None, text), "info": (None, info(version) if with_log else f"версия {version}")})
        if not isinstance(r, dict) or "report" not in r:
            raise RuntimeError("сервер бота ещё не обновлён")
    except Exception as e:
        return {"ok": False, "error": f"Не отправилось: {e}"}
    lost = 0
    for i, item in enumerate(files, 1):
        if step:
            step(i, len(files))
        lost += not _file(cfg, {"client": me, "report": r["report"]}, item)
    return {"ok": True, "lost": lost, "bot": "" if r.get("chat") or not r.get("bot") else f"https://t.me/{r['bot']}?start=r{me}"}
