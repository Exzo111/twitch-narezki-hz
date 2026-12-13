import re
"""Уведомления: Telegram-бот (ролики прямо в личку) и всплывающее уведомление Windows."""
import os
import time

from util import APP_DIR, ROOT, log, save_config

API = "https://api.telegram.org/bot{token}/{method}"
TG_LIMIT = 49 * 1024 * 1024  # Telegram-боты отправляют файлы до 50 МБ


def hide_token(text, token=None):
    """Убирает токен бота из текста ошибки, чтобы он не попал в лог или на скриншот."""
    text = str(text)
    if token:
        text = text.replace(token, "<токен>")
    return re.sub(r"bot\d+:[\w-]+", "bot<токен>", text)


def _tg(token, method, timeout=30, **kw):
    import requests
    try:
        r = requests.post(API.format(token=token, method=method), timeout=timeout, **kw)
    except requests.RequestException as e:
        kind = "нет связи с Telegram" if isinstance(e, requests.ConnectionError) else "Telegram не ответил вовремя"
        raise RuntimeError(f"{kind} ({type(e).__name__})") from None
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(data.get("description") or f"HTTP {r.status_code}")
    return data["result"]


def telegram_setup(token):
    """Проверяет токен, находит твой чат (по сообщению /start) и шлёт тестовое сообщение."""
    token = (token or "").strip()
    if not token or ":" not in token:
        return {"ok": False, "error": "Это не похоже на токен. Он выглядит так: 123456789:AAH…"}
    try:
        me = _tg(token, "getMe")
    except Exception as e:
        return {"ok": False, "error": f"Telegram не принял токен: {e}"}
    try:
        updates = _tg(token, "getUpdates", data={"limit": 100, "timeout": 0})
    except Exception as e:
        return {"ok": False, "error": f"Не получилось прочитать сообщения бота: {e}"}
    chat_id = None
    for u in reversed(updates):
        # обычное сообщение, нажатие Start (my_chat_member), кнопки — любое событие из личного чата с ботом
        for key in ("message", "edited_message", "my_chat_member", "channel_post"):
            obj = u.get(key) or {}
            chat = obj.get("chat") or {}
            if chat.get("type") == "private":
                chat_id = chat.get("id")
                break
        if not chat_id and u.get("callback_query"):
            chat_id = (u["callback_query"].get("from") or {}).get("id")
        if chat_id:
            break
    if not chat_id:
        # если у бота включён вебхук, getUpdates ничего не отдаёт — выключаем его и пробуем ещё раз
        try:
            info = _tg(token, "getWebhookInfo")
            if info.get("url"):
                _tg(token, "deleteWebhook")
                return telegram_setup(token)
        except Exception:
            pass
    if not chat_id:
        return {"ok": False, "error": f"Бот @{me.get('username')} пока не получил от тебя ни одного сообщения. "
                                      f"Открой именно его в Telegram, напиши ему любое слово (например «привет») "
                                      f"и сразу нажми «Проверить» ещё раз."}
    try:
        _tg(token, "sendMessage", data={"chat_id": chat_id, "text": "✂️ StreamClipper подключён! Сюда будут приходить готовые ролики."})
    except Exception as e:
        return {"ok": False, "error": f"Не получилось отправить сообщение: {e}"}
    save_config({"telegram_token": token, "telegram_chat_id": chat_id, "telegram_enabled": True})
    return {"ok": True, "bot": me.get("username"), "chat_id": chat_id}


def telegram_clip(cfg, path, i, n, text=""):
    """Отправляет готовый ролик в Telegram (если включено)."""
    token, chat = cfg.get("telegram_token"), cfg.get("telegram_chat_id")
    if not (cfg.get("telegram_enabled") and token and chat):
        return False
    caption = f"🎬 Ролик {i} из {n}" + (f"\n{text[:180]}…" if text else "")
    size = os.path.getsize(path)
    if size > TG_LIMIT:
        _tg(token, "sendMessage", data={"chat_id": chat, "text": f"{caption}\n\nРолик весит {size // 1048576} МБ — "
                                                                  "Telegram не пропускает больше 50 МБ, он в папке на компьютере."})
        return False
    for attempt in range(3):
        try:
            with open(path, "rb") as f:
                _tg(token, "sendVideo", timeout=300, data={"chat_id": chat, "caption": caption,
                                                           "supports_streaming": "true", "width": 1080, "height": 1920},
                    files={"video": (os.path.basename(path), f, "video/mp4")})
            log(f"Отправил в Telegram: {os.path.basename(path)}")
            return True
        except Exception as e:
            if attempt == 2:
                raise
            log(f"Telegram: повторяю отправку ({e})")
            time.sleep(3)
    return False


def _caption(path, num):
    from util import probe_duration
    try:
        d = int(round(probe_duration(path)))
    except Exception:
        d = 0
    mb = os.path.getsize(path) / 1048576
    return f"#{num} · {d // 60}:{d % 60:02d} · {mb:.1f} МБ"


def telegram_batch(cfg, paths, size=5, nums=None):
    """Отправляет ролики альбомами по 5 штук. Подпись — только номер, длина и вес."""
    import json as _json
    token, chat = cfg.get("telegram_token"), cfg.get("telegram_chat_id")
    if not (cfg.get("telegram_enabled") and token and chat) or not paths:
        return 0
    sent = 0
    nums = nums or list(range(1, len(paths) + 1))
    ok_paths = [(n, p) for n, p in zip(nums, paths) if os.path.getsize(p) <= TG_LIMIT]
    for i, p in zip(nums, paths):
        if os.path.getsize(p) > TG_LIMIT:
            log(f"Telegram: #{i} весит больше 50 МБ — не отправлен")
    for k in range(0, len(ok_paths), size):
        group = ok_paths[k:k + size]
        for attempt in range(3):
            files, media = {}, []
            handles = []
            try:
                for j, (num, p) in enumerate(group):
                    f = open(p, "rb")
                    handles.append(f)
                    files[f"v{j}"] = (os.path.basename(p), f, "video/mp4")
                    media.append({"type": "video", "media": f"attach://v{j}", "caption": _caption(p, num),
                                  "supports_streaming": True, "width": 1080, "height": 1920})
                if len(group) == 1:
                    num, p = group[0]
                    _tg(token, "sendVideo", timeout=600, data={"chat_id": chat, "caption": _caption(p, num),
                                                               "supports_streaming": "true", "width": 1080, "height": 1920},
                        files={"video": files["v0"]})
                else:
                    _tg(token, "sendMediaGroup", timeout=900, data={"chat_id": chat, "media": _json.dumps(media)},
                        files=files)
                sent += len(group)
                log(f"Telegram: отправил ролики {group[0][0]}–{group[-1][0]}")
                break
            except Exception as e:
                if len(group) > 1 and ("too large" in str(e).lower() or "413" in str(e)):
                    log("Telegram: альбом слишком тяжёлый — отправляю по одному")
                    for num, p in group:
                        sent += telegram_batch(cfg, [p], nums=[num])
                    break
                if attempt == 2:
                    log(f"Telegram: не отправились ролики {group[0][0]}–{group[-1][0]}: {e}")
                else:
                    time.sleep(5)
            finally:
                for f in handles:
                    f.close()
    return sent


def toast(title, msg, open_path=None):
    if os.name != "nt":
        return
    try:
        from winotify import Notification
        n = Notification(app_id="StreamClipper", title=title, msg=msg,
                         icon=os.path.join(APP_DIR, "ui", "logo.png"),
                         launch=("file:///" + open_path.replace("\\", "/")) if open_path else "")
        n.show()
    except Exception as e:
        log(f"Уведомление Windows не показалось: {e}")


def done(cfg, count, out_dir):
    if cfg.get("notify_windows", True):
        toast("Ролики готовы ✂️", f"Нарезал {count} роликов. Нажми, чтобы открыть папку.", out_dir)


def send_file_now(cfg, path):
    """Кнопка «В Telegram» в редакторе."""
    if not (cfg.get("telegram_token") and cfg.get("telegram_chat_id")):
        raise RuntimeError("Сначала подключи бота в Настройках")
    import re
    m = re.search(r"(\d+)", os.path.splitext(os.path.basename(path))[0])
    num = int(m.group(1)) if m else 1
    return bool(telegram_batch(dict(cfg, telegram_enabled=True), [path], nums=[num]))


_ = ROOT
