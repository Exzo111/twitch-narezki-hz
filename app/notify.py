"""Уведомления: Telegram (ролики прямо в личку) и всплывающее уведомление Windows.

Два способа Telegram:
  relay — общий бот StreamClipper: в программу вставляется код из бота, ролики идут через сервер-посредник
          (Cloudflare), токен бота хранится только там;
  own   — свой бот: токен от @BotFather вставляется прямо в программу.
"""
import os
import re
import threading
import time

from util import CANCEL, APP_DIR, ROOT, WORK, log, read_json, save_config, write_json

API = "https://api.telegram.org/bot{token}/{method}"
TG_LIMIT = 49 * 1024 * 1024  # Telegram-боты отправляют файлы до 50 МБ
LIGHT = "\nКопия для Telegram, оригинал в лучшем качестве на компьютере"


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


# ---------------- общий бот (через посредника) ----------------

def relay_url(cfg=None):
    cfg = cfg or {}
    u = (cfg.get("relay_url") or "").strip()
    if not u:
        try:
            with open(os.path.join(APP_DIR, "relay.txt"), encoding="utf-8") as f:
                u = f.read().strip()
        except OSError:
            u = ""
    return u.rstrip("/")


def mode(cfg):
    m = cfg.get("telegram_mode")
    if not m:  # кто уже подключил своего бота раньше — у того так и остаётся
        m = "own" if cfg.get("telegram_token") else "relay"
    return m


def ready(cfg):
    """Подключён ли Telegram (любым способом)."""
    if mode(cfg) == "relay":
        return bool(cfg.get("telegram_code") and relay_url(cfg))
    return bool(cfg.get("telegram_token") and cfg.get("telegram_chat_id"))


def _relay(cfg, path, method="GET", timeout=30, **kw):
    import requests
    base = relay_url(cfg)
    if not base:
        raise RuntimeError("адрес общего бота не задан")
    try:
        r = requests.request(method, base + path, headers={"X-SC-Code": cfg.get("telegram_code", "")}, timeout=timeout, **kw)
    except requests.RequestException as e:
        kind = "нет связи с сервером бота" if isinstance(e, requests.ConnectionError) else "сервер бота не ответил вовремя"
        raise RuntimeError(f"{kind} ({type(e).__name__})") from None
    try:
        data = r.json()
    except ValueError:
        raise RuntimeError(f"сервер бота ответил странно (HTTP {r.status_code})") from None
    if not data.get("ok"):
        raise RuntimeError(data.get("description") or f"HTTP {r.status_code}")
    return data.get("result", data)


def call(cfg, method, timeout=30, data=None, files=None):
    """Вызов Telegram любым способом: через общего бота или напрямую своим токеном."""
    data = dict(data or {})
    if mode(cfg) == "relay":
        data.pop("chat_id", None)  # чат подставит сервер по коду
        return _relay(cfg, "/tg/" + method, "POST", timeout=timeout, data=data, files=files)
    data.setdefault("chat_id", cfg.get("telegram_chat_id"))
    return _tg(cfg.get("telegram_token"), method, timeout=timeout, data=data, files=files)


def relay_setup(code, cfg):
    """Проверяет код из общего бота и шлёт тестовое сообщение."""
    code = (code or "").strip().upper()
    if not re.fullmatch(r"SC-[A-Z0-9]{4}-[A-Z0-9]{4}", code):
        return {"ok": False, "error": "Код выглядит так: SC-AB12-CD34. Его выдаёт бот по команде /start"}
    test = dict(cfg, telegram_code=code, telegram_mode="relay")
    try:
        info = _relay(test, "/check")
        call(test, "sendMessage", data={"text": "✂️ StreamClipper подключён! Сюда будут приходить готовые ролики."})
    except Exception as e:
        return {"ok": False, "error": str(e)}
    save_config({"telegram_code": code, "telegram_mode": "relay", "telegram_enabled": True})
    return {"ok": True, "bot": (info or {}).get("bot", "")}


def relay_bot(cfg):
    try:
        return _relay(dict(cfg, telegram_code=""), "/info").get("bot", "")
    except Exception:
        return ""


# ---------------- свой бот ----------------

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
    save_config({"telegram_token": token, "telegram_chat_id": chat_id, "telegram_enabled": True, "telegram_mode": "own"})
    return {"ok": True, "bot": me.get("username"), "chat_id": chat_id}


def telegram_clip(cfg, path, i, n, text=""):
    """Отправляет готовый ролик в Telegram (если включено)."""
    if not (cfg.get("telegram_enabled") and ready(cfg)):
        return False
    caption = f"🎬 Ролик {i} из {n}" + (f"\n{text[:180]}…" if text else "")
    size = os.path.getsize(path)
    if size > TG_LIMIT:
        call(cfg, "sendMessage", data={"text": f"{caption}\n\nРолик весит {size // 1048576} МБ — "
                                               "Telegram не пропускает больше 50 МБ, он в папке на компьютере."})
        return False
    for attempt in range(3):
        try:
            with open(path, "rb") as f:
                call(cfg, "sendVideo", timeout=300, data={"caption": caption, "supports_streaming": "true",
                                                          "width": 1080, "height": 1920},
                     files={"video": (os.path.basename(path), f, "video/mp4")})
            log(f"Отправил в Telegram: {os.path.basename(path)}")
            return True
        except Exception as e:
            if attempt == 2:
                raise
            log(f"Telegram: повторяю отправку ({e})")
            time.sleep(3)
    return False


_FAILED = os.path.join(WORK, "tg_failed.json")
_failed_lock = threading.Lock()


def mark_failed(path, why):
    """Запоминает, что ролик не ушёл в Telegram (why: "big" — тяжелее 50 МБ, "error" — ошибка), чтобы показать значок в библиотеке. None — ушёл."""
    try:
        with _failed_lock:
            d = {p: v for p, v in (read_json(_FAILED, None) or {}).items() if os.path.exists(p)}
            key = os.path.abspath(path)
            if not why and key not in d:
                return
            d.pop(key, None)
            if why:
                d[key] = {"why": why, "mtime": os.path.getmtime(path)}
            write_json(_FAILED, d)
    except Exception as e:
        log(f"Telegram: не запомнил, что ролик не отправлен ({str(e)[:100]})")


def failed():
    """{путь: причина}. Ролик перемонтировали — старая отметка не считается."""
    out = {}
    for p, v in (read_json(_FAILED, None) or {}).items():
        try:
            if abs(os.path.getmtime(p) - v["mtime"]) < 1:
                out[p] = v["why"]
        except (OSError, KeyError, TypeError):
            pass
    return out


def _limit(cfg):
    """Сколько можно отправить за раз: общий бот идёт через сервер, у него запас меньше."""
    return 40 * 1024 * 1024 if mode(cfg) == "relay" else TG_LIMIT


def light_copy(path, limit):
    """Облегчённая копия для Telegram. Оригинал остаётся на компьютере нетронутым."""
    from util import probe_duration, ffmpeg_bin, run, video_encoder_args
    d = os.path.join(WORK, "tg_copy")
    os.makedirs(d, exist_ok=True)
    out = os.path.join(d, f"{int(time.time() * 1000)}_{os.path.basename(path)}")
    sec = max(1.0, probe_duration(path))
    for share in (.93, .8, .65):  # кодировщик может немного перебрать — тогда ещё раз поменьше
        kb = max(300, int((limit * 8 * share / sec - 128_000) / 1000))
        run([ffmpeg_bin(), "-y", "-v", "error", "-i", path, *video_encoder_args("final", kb * 1000), "-maxrate", f"{int(kb * 1.5)}k",
             "-bufsize", f"{kb * 2}k", "-c:a", "copy", "-movflags", "+faststart", "-f", "mp4", out], grow=out)
        if os.path.getsize(out) <= limit:
            return out
    os.remove(out)
    raise RuntimeError("копия всё равно слишком большая")


def _caption(path, num, who=""):
    from util import probe_duration
    try:
        d = int(round(probe_duration(path)))
    except Exception:
        d = 0
    mb = os.path.getsize(path) / 1048576
    return (f"{who} · " if who else "") + f"#{num} · {d // 60}:{d % 60:02d} · {mb:.1f} МБ"


def _heading(cfg, who, title, n):
    """Плашка перед роликами нового стрима: чьи они. Так ролики разных стримеров в чате не смешиваются."""
    tag = "#" + re.sub(r"\W+", "_", who) if who else ""
    lines = ["▬" * 14, f"🎬 {(who or 'Ролики').upper()}"]
    if title:
        lines.append(title.strip()[:150])
    lines.append(f"{time.strftime('%d.%m.%Y')} · роликов: {n}" + (f" · {tag}" if tag else ""))
    lines.append("▬" * 14)
    for attempt in range(2):
        try:
            call(cfg, "sendMessage", data={"text": "\n".join(lines)})
            return
        except Exception as e:
            if attempt:
                log(f"Telegram: плашка со стримером не отправилась ({str(e)[:100]})")
            else:
                time.sleep(3)


def telegram_batch(cfg, paths, size=5, nums=None, who="", title="", head=False):
    """Отправляет ролики альбомами по 5 штук. Подпись — стример, номер, длина и вес. head — сначала плашка с именем стримера."""
    if not (cfg.get("telegram_enabled") and ready(cfg)) or not paths:
        return 0
    sent = 0
    if head:
        _heading(cfg, who, title, len(paths))
    nums = nums or list(range(1, len(paths) + 1))
    ok_paths = list(zip(nums, paths))
    limit = _limit(cfg)
    # альбомы по 5, но не тяжелее, чем Telegram (или сервер общего бота) принимает за раз
    groups, cur, cur_mb = [], [], 0.0
    cap_mb = limit / 1048576
    for item in ok_paths:
        mb = min(os.path.getsize(item[1]), limit) / 1048576
        if cur and (len(cur) >= size or cur_mb + mb > cap_mb):
            groups.append(cur)
            cur, cur_mb = [], 0.0
        cur.append(item)
        cur_mb += mb
    if cur:
        groups.append(cur)
    for group in groups:
        if CANCEL.is_set():
            log("Telegram: отправку остановил, остальные ролики — в папке")
            break
        ready_group, copies = [], []
        for num, p in group:
            src = p
            if os.path.getsize(p) > limit:
                log(f"Telegram: #{num} весит {os.path.getsize(p) // 1048576} МБ — делаю для Telegram копию полегче, оригинал не трогаю")
                try:
                    src = light_copy(p, limit)
                    copies.append(src)
                except Exception as e:
                    log(f"Telegram: #{num} не отправлен, копия не получилась ({str(e)[:120]})")
                    mark_failed(p, "big")
                    continue
            ready_group.append((num, p, src))
        try:
            sent += _send_group(cfg, ready_group, who) if ready_group else 0
        finally:
            for c in copies:
                try:
                    os.remove(c)
                except OSError:
                    pass
    return sent


def _send_group(cfg, group, who=""):
    """Один альбом: [(номер, ролик, что отправляем — сам ролик или его облегчённая копия)]. Возвращает, сколько ушло."""
    import json as _json
    for attempt in range(3):
        files, media = {}, []
        handles = []
        try:
            for j, (num, orig, p) in enumerate(group):
                f = open(p, "rb")
                handles.append(f)
                files[f"v{j}"] = (os.path.basename(p), f, "video/mp4")
                media.append({"type": "video", "media": f"attach://v{j}", "caption": _caption(p, num, who) + ("" if p == orig else LIGHT),
                              "supports_streaming": True, "width": 1080, "height": 1920})
            if len(group) == 1:
                num, orig, p = group[0]
                call(cfg, "sendVideo", timeout=600, data={"caption": _caption(p, num, who) + ("" if p == orig else LIGHT), "supports_streaming": "true",
                                                          "width": 1080, "height": 1920},
                     files={"video": files["v0"]})
            else:
                call(cfg, "sendMediaGroup", timeout=900, data={"media": _json.dumps(media)}, files=files)
            for _n, orig, _p in group:
                mark_failed(orig, None)
            log(f"Telegram: отправил ролики {group[0][0]}–{group[-1][0]}")
            return len(group)
        except Exception as e:
            if len(group) > 1 and ("too large" in str(e).lower() or "413" in str(e)):
                log("Telegram: альбом слишком тяжёлый — отправляю по одному")
                return sum(_send_group(cfg, [g], who) for g in group)
            if attempt == 2:
                log(f"Telegram: не отправились ролики {group[0][0]}–{group[-1][0]}: {e}")
                for _n, orig, _p in group:
                    mark_failed(orig, "error")
            else:
                time.sleep(5)
        finally:
            for f in handles:
                f.close()
    return 0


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


def send_file_now(cfg, path, who=""):
    """Кнопка «В Telegram» в редакторе."""
    if not ready(cfg):
        raise RuntimeError("Сначала подключи Telegram в Настройках")
    m = re.search(r"(\d+)", os.path.splitext(os.path.basename(path))[0])
    num = int(m.group(1)) if m else 1
    return bool(telegram_batch(dict(cfg, telegram_enabled=True), [path], nums=[num], who=who))


_ = ROOT
