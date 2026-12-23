"""Управление программой с телефона через твоего Telegram-бота.

Команды (работают только из твоего чата, который подключён в Настройках):
  /cut [ссылка]  — нарезать последний стрим или стрим по ссылке  (или текстом: «нарезать»)
  /status        — что сейчас делает программа                    («статус»)
  /stop          — остановить нарезку                             («стоп»)
  /last          — прислать ролики последнего стрима              («последние»)
  /channels      — кто из стримеров сейчас в эфире                («каналы»)
"""
import glob
import json
import os
import time

from util import CANCEL, OUTPUT, WORK, load_config, log

OFFSET_FILE = os.path.join(WORK, "tg_offset.json")
HELP = ("✂️ StreamClipper на связи. Команды:\n"
        "/cut — нарезать последний стрим (можно добавить ник или ссылку; если уже режу, встанет в очередь)\n"
        "/status — что сейчас происходит\n"
        "/stop — остановить нарезку\n"
        "/last — прислать ролики последнего стрима\n"
        "/channels — кто сейчас в эфире")


def _offset():
    try:
        with open(OFFSET_FILE, encoding="utf-8") as f:
            return int(json.load(f).get("offset", 0))
    except Exception:
        return 0


def _save_offset(v):
    os.makedirs(WORK, exist_ok=True)
    with open(OFFSET_FILE, "w", encoding="utf-8") as f:
        json.dump({"offset": v}, f)


def _cmd(text):
    t = (text or "").strip()
    low = t.lower()
    word = low.split()[0] if low else ""
    word = word.split("@")[0]
    arg = t.split(maxsplit=1)[1] if len(t.split(maxsplit=1)) > 1 else ""
    table = {"/start": "help", "/help": "help", "помощь": "help", "/cut": "cut", "нарезать": "cut", "нарежь": "cut",
             "/status": "status", "статус": "status", "/stop": "stop", "стоп": "stop", "/last": "last",
             "последние": "last", "/channels": "channels", "каналы": "channels"}
    if word.startswith("https://") and "twitch.tv" in word:
        return "cut", t
    return table.get(word), arg


def loop(api):
    CANCEL.ignore()
    while True:  # любая ошибка (занят файл настроек и т.п.) не должна навсегда выключить команды
        try:
            _loop(api)
        except Exception as e:
            log(f"Telegram-команды: {str(e)[:120]}")
            time.sleep(30)


def _loop(api):
    """Длинный опрос getUpdates. api — объект окна (start/cancel/статус)."""
    import notify
    _set_commands_done = set()
    fails, last_cmd = 0, 0
    while True:
        cfg = load_config()
        if notify.mode(cfg) == "relay":
            if not (notify.ready(cfg) and cfg.get("telegram_commands", True)):
                time.sleep(30)
                continue
            # общий бот: команды лежат на сервере, забираем их раз в несколько секунд
            try:
                texts = notify._relay(cfg, "/poll", timeout=20)
            except Exception as e:
                fails += 1
                if fails == 20:
                    log(f"Telegram-команды: {str(e)[:120]}. Пробую дальше.")
                time.sleep(min(60, 8 + 4 * fails))
                continue
            if fails >= 20:
                log("Telegram-команды: связь снова есть")
            fails = 0
            for text in texts or []:
                what, arg = _cmd(text)
                if not what:
                    continue
                last_cmd = time.time()
                try:
                    reply = handle(api, what, arg, cfg)
                except Exception as e:
                    reply = f"Ошибка: {e}"
                if reply:
                    try:
                        notify.call(cfg, "sendMessage", data={"text": reply})
                    except Exception:
                        pass
            # у сервера общего бота есть суточный предел обращений на всех: когда ничего не происходит, спрашиваем реже
            time.sleep(8 if api.busy() or time.time() - last_cmd < 300 else 20)
            continue
        token, chat = cfg.get("telegram_token"), cfg.get("telegram_chat_id")
        if not (token and chat and cfg.get("telegram_commands", True)):
            time.sleep(30)
            continue
        if token not in _set_commands_done:
            try:
                notify._tg(token, "setMyCommands", data={"commands": json.dumps([
                    {"command": "cut", "description": "Нарезать последний стрим"},
                    {"command": "status", "description": "Что сейчас происходит"},
                    {"command": "stop", "description": "Остановить нарезку"},
                    {"command": "last", "description": "Прислать ролики последнего стрима"},
                    {"command": "channels", "description": "Кто сейчас в эфире"}])})
                _set_commands_done.add(token)
            except Exception:
                pass  # попробуем ещё раз на следующем круге
        try:
            updates = notify._tg(token, "getUpdates", timeout=40,
                                 data={"offset": _offset(), "timeout": 25, "allowed_updates": json.dumps(["message"])})
        except Exception as e:
            fails += 1
            # короткие обрывы связи — обычное дело, пишем в лог только если не проходит ~5 минут
            if fails == 6:
                log(f"Telegram-команды: {notify.hide_token(e, token)[:120]}. Пробую дальше.")
            time.sleep(min(60, 10 * fails))
            continue
        if fails >= 6:
            log("Telegram-команды: связь снова есть")
        fails = 0
        for u in updates:
            _save_offset(u["update_id"] + 1)
            msg = u.get("message") or {}
            if (msg.get("chat") or {}).get("id") != chat:
                continue  # чужим командам не подчиняемся
            what, arg = _cmd(msg.get("text"))
            if not what:
                continue
            try:
                reply = handle(api, what, arg, cfg)
            except Exception as e:
                reply = f"Ошибка: {e}"
            if reply:
                try:
                    notify._tg(token, "sendMessage", data={"chat_id": chat, "text": reply})
                except Exception:
                    pass


def handle(api, what, arg, cfg):
    import notify
    if what == "help":
        return HELP
    if what == "status":
        return api.status_text()
    if what == "stop":
        if not api.busy():
            return "Сейчас ничего не режется."
        api.cancel()
        return "⏹ Останавливаю нарезку. Уже готовые ролики останутся."
    if what == "cut":
        a = arg.strip()
        who = a.lower().lstrip("@") if a and "/" not in a else ""
        if who and who not in api._channels():
            return f"Стримера {who} нет в программе. Есть: " + (", ".join(api._channels()) or "никого")
        ok = api.start(None if who else a or None, who or None)
        if ok == "queued":
            return "➕ Поставил в очередь, начну сразу после текущего. " + api.status_text()
        if not ok and api.busy():
            return "Этот стрим уже режется или стоит в очереди. " + api.status_text()
        return ("▶️ Начинаю нарезку " + ("стрима по ссылке" if a and not who else f"последнего стрима {who}" if who else "последнего стрима") +
                ". Пришлю ролики, когда будут готовы.") if ok else "Не получилось запустить нарезку."
    if what == "last":
        dirs = api._stream_dirs()
        if not dirs:
            return "Готовых роликов пока нет."
        files = sorted(glob.glob(os.path.join(glob.escape(dirs[0][1]), "*.mp4")),
                       key=lambda p: int(os.path.splitext(os.path.basename(p))[0])
                       if os.path.splitext(os.path.basename(p))[0].isdigit() else 999)
        n = notify.telegram_batch(dict(cfg, telegram_enabled=True), files, who=dirs[0][0] or "", head=True)
        return None if n else "Не получилось отправить ролики."
    if what == "channels":
        st = api.channel_status()
        lines = [("🔴 " if v else "⚫ ") + ch + (" — в эфире" if v else "") for ch, v in st.items()]
        return "\n".join(lines) or "Каналы не заданы."
    return None


_ = OUTPUT
