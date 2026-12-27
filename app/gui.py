"""StreamClipper — окно программы (интерфейс на HTML в стиле Muse, движок pywebview)."""
import base64
import glob
import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
import threading
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import yt
from util import (APP_DIR, BACKGROUNDS, CANCEL, STREAMER_BG, NO_WINDOW, OUTPUT, ROOT, WORK, Cancelled,  # noqa: E402
                  add_log_hook, add_progress_hook, all_balls, app_version, clean_nick, ensure_dirs, RUNNING, awake, ffmpeg_bin, for_streamer, load_config,
                  log, probe_duration, remove_config_keys, save_config)

VIDEO_EXT = (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v")
THUMBS = os.path.join(WORK, "thumbs")
UI = os.path.join(APP_DIR, "ui", "index.html")
ICON = os.path.join(APP_DIR, "icon.ico")

SETTING_KEYS = ["channel", "clips_per_stream", "min_clip_seconds", "max_clip_seconds", "end_padding_seconds",
                "chat_delay_seconds", "top_height", "top_zoom", "subtitle_size", "subtitle_uppercase",
                "subtitle_position", "watch_interval_minutes", "mute_swears",
                "notify_windows", "use_viewer_clips", "deep_pick", "variety", "project_keep_days", "target_mb", "cut_pauses", "max_pause",
                "speaker_switch", "speaker_speed", "subtitle_quality", "subtitle_dictionary", "hook_enabled",
                "chat_overlay", "parts_enabled", "channels", "telegram_commands",
                "yt_minutes", "subtitle_words", "subtitle_color", "subtitle_highlight", "subtitle_offset", "subtitle_outline",
                "chat_size", "chat_pos", "chat_rows", "chat_seconds", "chat_bg", "chat_max",
                "smooth", "glow", "clarity", "zoom_moments", "game_layout",
                "link_on", "link_text", "link_icon", "link_style", "link_color", "link_outline", "link_outline_color", "link_text_fade", "link_icon_fade", "link_pos", "link_size", "link_x", "link_y",
                "note_on", "note_text", "note_font", "note_size", "note_color", "note_style", "note_outline", "note_outline_color", "note_plate_color", "note_fade", "note_upper", "note_align", "note_angle", "note_pos", "note_x", "note_y", "note_when", "note_secs"]
# что из настроек может быть своим у каждого стримера (раздел «Стримеры»); остальное — общее для программы
OWN_KEYS = ["clips_per_stream", "min_clip_seconds", "max_clip_seconds", "end_padding_seconds", "chat_delay_seconds", "cut_pauses", "parts_enabled",
            "subtitle_quality", "subtitle_dictionary"]  # + render.MONTAGE


def to_trash(path):
    """Удаляет в Корзину Windows (можно восстановить). На других системах — обычное удаление."""
    path = os.path.abspath(path)
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                        ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                        ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]
        FO_DELETE, FOF_ALLOWUNDO, FOF_NOCONFIRMATION, FOF_SILENT, FOF_NOERRORUI = 3, 0x40, 0x10, 0x4, 0x400
        op = SHFILEOPSTRUCTW(None, FO_DELETE, path + "\0", None,
                             FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI, False, None, None)
        res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        return res == 0 and not op.fAnyOperationsAborted
    try:
        if os.path.isdir(path):
            shutil.rmtree(path)
        else:
            os.remove(path)
        return True
    except OSError:
        return False


def open_path(p):
    if os.name == "nt":
        os.startfile(p)
    else:
        subprocess.Popen(["xdg-open", p])


def thumb_data(video, width=240, at=1.5):
    """Превью видео как data:URI (кэш в temp/thumbs)."""
    os.makedirs(THUMBS, exist_ok=True)
    try:
        st = os.stat(video)
    except OSError:
        return None
    key = hashlib.md5(f"{video}|{st.st_size}|{st.st_mtime}|{width}".encode()).hexdigest()
    out = os.path.join(THUMBS, key + ".jpg")
    if not os.path.exists(out):
        try:
            subprocess.run([ffmpeg_bin(), "-y", "-v", "error", "-ss", str(at), "-i", video, "-frames:v", "1",
                            "-vf", f"scale={width}:-2", "-q:v", "4", out], creationflags=NO_WINDOW, timeout=30)
        except Exception:
            return None
    if not os.path.exists(out):
        return None
    with open(out, "rb") as f:
        return "data:image/jpeg;base64," + base64.b64encode(f.read()).decode()


_DUR = {}


def duration(p):
    try:
        k = (p, os.path.getmtime(p))
    except OSError:
        return 0
    if k not in _DUR:
        try:
            _DUR[k] = probe_duration(p)
        except Exception:
            _DUR[k] = 0
    return _DUR[k]


class Api:
    """Методы, которые вызывает интерфейс (window.pywebview.api.*)."""

    def __init__(self):
        self._window = None
        yt.update_soon()  # раз в 3 дня тихо обновляем загрузчик YouTube
        self._job_thread = None
        self._prep = {"proc": None, "frac": 0.0, "paused": False, "speed": None, "fails": 0, "wake": threading.Event()}
        self._cfg = load_config()
        self._lwc = 0
        self._jlock, self._plock = threading.RLock(), threading.RLock()
        self._running, self._cur_job, self._queue, self._qid = False, None, [], 0
        self._skip_urls, self._live_err = set(), set()
        self._bad_vods = {}  # записи, которые Twitch не отдаёт: слежка вернётся к ним через 3 часа
        self._discard = False
        self._cur_url = None
        self._live = None
        self._events = []
        self._qlock = threading.Lock()
        self._last_poll = 0
        self._started = False
        self._who = ""  # открытый раздел стримера: «Фоны» и «Настройки» работают с ним

    # ---------- связь с окном ----------
    def _js(self, fn, *args):
        """Событие для окна. Окно само забирает их через poll() — Python никогда не дёргает окно напрямую
        (прямые вызовы из потоков могли намертво повесить окно)."""
        with self._qlock:
            self._events.append({"fn": fn, "args": list(args)})
            if len(self._events) > 3000:
                del self._events[:1000]

    def poll(self):
        self._last_poll = time.time()
        with self._qlock:
            ev, self._events = self._events, []
        return ev

    # ---------- общее ----------
    def init(self):
        self._cfg = load_config()
        if not self._cfg.get("anims_v2"):  # новые залипалки включаем один раз после обновления
            anims = list(self._cfg.get("animations") or [])
            for k in ("hexagon", "plinko", "painter", "race"):
                if k not in anims:
                    anims.append(k)
            save_config({"animations": anims, "anims_v2": True})
            self._cfg = load_config()
        if any(k.startswith("tiktok_") for k in self._cfg_raw_keys()):  # черновики TikTok убраны — стираем их ключи
            remove_config_keys([k for k in self._cfg_raw_keys() if k.startswith("tiktok_")])
            self._cfg = load_config()
        if not self._cfg.get("anims_v4"):  # убраны анимации, которые не выходят 1 в 1 с примерами
            anims = [a for a in (self._cfg.get("animations") or []) if a not in ("glass", "spiral", "multiply", "plinko", "saw")]
            save_config({"animations": anims or ["rings"], "anims_v4": True, "anims_v3": True, "anims_v2": True})
            self._cfg = load_config()
        if not self._cfg.get("quality_v3"):  # 12 и 25 МБ раньше ставила сама программа; на телефоне после сжатия TikTok 25 от 16 не отличить
            save_config({"quality_v3": True, **({"target_mb": 16} if int(self._cfg.get("target_mb") or 0) in (12, 25) else {})})
            self._cfg = load_config()
        if not self._cfg.get("quality_v4"):  # то же в разделах стримеров: 25 туда попало копией общих настроек
            profs = {n: ({**p, "cfg": {**p["cfg"], "target_mb": 16}} if int((p.get("cfg") or {}).get("target_mb") or 0) in (12, 25) else p)
                     for n, p in (self._cfg.get("profiles") or {}).items()}
            save_config({"quality_v4": True, **({"profiles": profs} if profs else {})})
            self._cfg = load_config()
        self._last_poll = time.time()
        if not self._started:
            self._started = True
            threading.Thread(target=self._after_start, daemon=True).start()
        return {
            "version": app_version(),
            "channel": self._cfg["channel"],
            "autostart": self._autostart_on(),
            "settings": {k: self._cfg.get(k) for k in SETTING_KEYS},
            "background": "folder",
            "balls": [{"id": k, "name": v[1], "on": k in (self._cfg.get("balls") or [])}
                      for k, v in __import__("balls").SCENES.items()],
            "animations": self._cfg.get("animations", []),
            "busy": self.busy(), "queue": self.queue(), "ai": self.ai_state(),
            "telegram": self._tg_state(),
            "news": self._news(),
            "twitch_keys": bool(self._cfg.get("twitch_client_id") and self._cfg.get("twitch_client_secret")),
            "channels": self._channels(),
            "chan_status": self.channel_status(),
        }

    def open(self, path):
        open_path(path)

    def reveal(self, path):
        if os.name == "nt":
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        else:
            open_path(os.path.dirname(path))

    def open_dir(self, which):
        d = {"out": OUTPUT, "bg": self._bg_dir() or BACKGROUNDS}.get(which, ROOT)
        if which == "out" and self._who and os.path.isdir(os.path.join(OUTPUT, self._who)):
            d = os.path.join(OUTPUT, self._who)
        os.makedirs(d, exist_ok=True)
        open_path(d)

    # ---------- разделы стримеров ----------
    def _profile(self, who):
        return dict((self._cfg.get("profiles") or {}).get(who) or {})

    def _save_profile(self, who, **new):
        with self._plock:  # два быстрых нажатия не должны затереть друг друга
            ps = dict(load_config().get("profiles") or {})
            ps[who] = {**(ps.get(who) or {}), **new}
            save_config({"profiles": ps})
            self._cfg = load_config()

    def _own_keys(self):
        import render
        return OWN_KEYS + render.MONTAGE

    def _bg_dir(self, who=None):
        """Папка своих фонов открытого раздела; None — раздел пользуется общими."""
        who = self._who if who is None else who
        return os.path.join(STREAMER_BG, who) if who and self._profile(who).get("own_bg") else None

    def streamers(self):
        """Карточки раздела «Стримеры»."""
        st, count = self.channel_status(), {}
        for ch, d in self._stream_dirs():
            c = count.setdefault((ch or "").lower(), [0, 0, None])
            fs = [f for f in glob.glob(os.path.join(glob.escape(d), "*.mp4")) if ".tmp" not in os.path.basename(f)]
            c[0] += len(fs)
            c[1] += 1
            c[2] = c[2] or (max(fs, key=os.path.getmtime) if fs else None)
        out = []
        for ch in self._channels():
            n = count.get(ch, [0, 0, None])
            p = self._profile(ch)
            out.append({"nick": ch, "live": st.get(ch), "clips": n[0], "streams": n[1], "thumb": thumb_data(n[2], 240) if n[2] else None,
                        "own": bool(p.get("own")), "own_bg": bool(p.get("own_bg")), "watch": ch in self._watched()})
        return out

    def add_streamer(self, text):
        import re
        nicks = [n for n in (clean_nick(x) for x in re.split(r"[\s,;]+", str(text or ""))) if re.fullmatch(r"[a-z0-9_]{2,25}", n)]
        if not nicks:
            return {"ok": False, "error": "Впиши ник или ссылку на канал Twitch"}
        chans = self._channels()
        new = [n for n in dict.fromkeys(nicks) if n not in chans]
        if not new:
            return {"ok": False, "error": "Такой стример уже есть"}
        self._set_channels(chans + new)
        return {"ok": True, "nick": new[0]}

    def _set_channels(self, chans):
        save_config({"channel": chans[0] if chans else "", "channels": chans})
        self._cfg = load_config()
        self._chan_status = {c: self.channel_status().get(c) for c in chans}
        self._js("onChannels", self._chan_status)

    def main_streamer(self, who):
        """Первый в списке: его последний стрим берёт команда /cut в Telegram без ника."""
        self._set_channels([who] + [c for c in self._channels() if c != who])
        return True

    def remove_streamer(self, who):
        """Убирает раздел и его настройки. Ролики и папка с фонами остаются на компьютере."""
        self._set_channels([c for c in self._channels() if c != who])
        ps = dict(load_config().get("profiles") or {})
        ps.pop(who, None)
        save_config({"profiles": ps, "watch_who": self._watched()})
        self._cfg = load_config()
        if self._who == who:
            self._who = ""
        return True

    def section(self, who=""):
        """Открыть раздел стримера ("" — общие настройки): его настройки, шарики и что в нём своё."""
        import balls
        import link
        self._cfg = load_config()
        self._who = who if who in self._channels() else ""
        c, p = for_streamer(self._cfg, self._who), self._profile(self._who)
        return {"who": self._who, "own": bool(p.get("own")), "own_bg": bool(p.get("own_bg")), "frame": bool(p.get("game_frame")),
                "watch": self._who in self._watched(), "undo": (self._cfg.get("import_undo") or {}).get("who", None) == self._who,
                "settings": {k: c.get(k) for k in SETTING_KEYS}, "icons": link.BUILTIN + self.my_icons(),
                "balls": [{"id": k, "name": v[1], "on": k in (c.get("balls") or [])} for k, v in balls.SCENES.items()]}

    def section_own(self, what, on, who=None):
        """Переключатели «Свои настройки» и «Свои фоны» в разделе. Включили впервые — начинаем с копии общих."""
        who = self._who if who is None else who
        if who not in self._channels():
            return self.section("")
        p = self._profile(who)
        if what == "bg":
            new = {"own_bg": bool(on)}
            if on and "balls" not in p:
                new["balls"] = list(self._cfg.get("balls") or [])
            if on:
                os.makedirs(os.path.join(STREAMER_BG, who), exist_ok=True)
        else:
            new = {"own": bool(on)}
            if on and not p.get("cfg"):
                new["cfg"] = {k: self._cfg[k] for k in self._own_keys() if k in self._cfg}
        self._save_profile(who, **new)
        self._prep["wake"].set()
        return self.section(who)

    def forget_frame(self):
        """Забыть рамки вебки и игры, запомненные для стримера: дальше программа ищет вебку сама."""
        if self._who:
            self._save_profile(self._who, game_frame=None)
        return self.section(self._who)

    # ---------- нейросеть ----------
    def ai_state(self):
        """Для настроек. Сами ключи в окно не отдаём — только есть ли они."""
        import ai
        c = self._cfg
        return {"on": ai.active(c) or "", "list": [{"id": k, "name": v["name"], "site": v["site"], "key": bool(ai.key(c, k)), "vision": v["vision"],
                                                     "model": (c.get("ai_models") or {}).get(k, "")} for k, v in ai.PROVIDERS.items()],
                "url": c.get("ai_url", ""), "vision": bool(c.get("ai_vision", True))}

    def ai_save(self, p, key="", model="", url="", vision=True):
        """«Проверить и подключить»: сохраняем, только если нейросеть ответила. p пустой — выключить."""
        import ai
        if not p:
            save_config({"ai_provider": "", "ai_vision": bool(vision)})
            self._cfg = load_config()
            return {"ok": True, "state": self.ai_state()}
        keys, ms = dict(self._cfg.get("ai_keys") or {}), dict(self._cfg.get("ai_models") or {})
        if str(key or "").strip():
            keys[p] = str(key).strip()
        ms[p] = str(model or "").strip()
        new = {"ai_provider": p, "ai_keys": keys, "ai_models": ms, "ai_vision": bool(vision)}
        if p == "other":
            new["ai_url"] = str(url or "").strip()
        res = ai.check({**self._cfg, **new}, p)
        if res["ok"]:
            save_config(new)
            self._cfg = load_config()
            log(f"Нейросеть подключена: {ai.PROVIDERS[p]['name']}, модель {res['model']}")
        return {**res, "state": self.ai_state()}

    # ---------- плашка со ссылкой ----------
    def my_icons(self):
        """Свои значки: {id, картинка}."""
        import link
        out = []
        for i in link.my_icons():
            try:
                with open(link.icon_path(i), "rb") as f:
                    out.append({"id": i, "img": "data:image/png;base64," + base64.b64encode(f.read()).decode()})
            except OSError:
                pass
        return out

    def add_icon(self, data):
        import link
        try:
            i = link.add_icon(base64.b64decode(str(data).split(",", 1)[-1]))
        except Exception as e:
            log(f"Значок не добавился: {str(e)[:150]}")
            return {"ok": False, "error": "Эта картинка не открывается. Нужен PNG, JPG или WEBP"}
        return {"ok": True, "id": i, "icons": link.BUILTIN + self.my_icons()}

    def delete_icon(self, i):
        import link
        p = link.icon_path(i) if str(i).startswith("my:") else None
        if p:
            to_trash(p)
        return link.BUILTIN + self.my_icons()

    def link_image(self, cfg, who=None):
        """Плашка картинкой — для предпросмотра в настройках и редакторе (та же, что попадёт в ролик)."""
        import link
        return self._picture(link.image, "link_", cfg, who)

    def note_image(self, cfg, who=None):
        """То же для своей надписи."""
        import note
        return self._picture(note.image, "note_", cfg, who)

    def _picture(self, draw, prefix, cfg, who):
        import io
        c = {**self._cfg, **self._clean(cfg or {}, [k for k in SETTING_KEYS if k.startswith(prefix)])}
        try:
            im = draw(c, self._who if who is None else who)
        except Exception as e:
            log(f"Предпросмотр: {str(e)[:150]}")
            im = None
        if not im:
            return None
        b = io.BytesIO()
        im.save(b, "PNG")
        return {"img": "data:image/png;base64," + base64.b64encode(b.getvalue()).decode(), "w": im.width, "h": im.height}

    # ---------- нарезка ----------
    def start(self, url=None, who=None):
        """Начать нарезку. Если уже что-то режется, стрим встаёт в очередь и начнётся сам. Возвращает "started", "queued" или False (уже есть)."""
        import re
        job = {"url": (url or "").strip().strip('"') or None, "who": who or ""}
        if not job["url"] and not job["who"]:
            job["who"] = (self._channels() or [""])[0]
        m = re.search(r"twitch\.tv/(?:videos/|[^/]+/v(?:ideo)?/)(\d+)", job["url"] or "")
        job["name"] = (f"запись {m.group(1)}" if m else os.path.basename((job["url"] or "").rstrip("/\\"))) if job["url"] else job["who"]
        job["key"] = m.group(1) if m else job["url"] or "последний стрим " + job["who"]
        return self._enqueue(job)

    def start_clips(self, links, who=""):
        """Готовые клипы по ссылкам: из каждого — один ролик. Встаёт в ту же очередь, что и стримы."""
        import clips
        links = [u for u in dict.fromkeys(str(x).strip() for x in links or []) if clips.is_link(u)][:50]
        if not links:
            return False
        return self._enqueue({"url": None, "links": links, "who": who or "", "name": f"клипы ({len(links)})", "key": "клипы " + who + " ".join(sorted(links))})

    def _enqueue(self, job):
        same = lambda q: q and q["key"] == job["key"]
        with self._jlock:
            alive = self._job_thread and self._job_thread.is_alive() and self._running
            if alive:
                if same(self._cur_job) or any(same(q) for q in self._queue):
                    return False
                self._qid += 1
                self._queue.append({**job, "id": self._qid})
                self._js("onQueue", self.queue())
                return "queued"
            self._running, self._cur_job = True, job
            CANCEL.clear()
            self._discard = False
            self._started_at = time.time()
            self._progress = (0, "audio", "Запускаю")
            self._job_thread = threading.Thread(target=self._work, daemon=True)
            self._job_thread.start()
        self._js("onQueue", self.queue())
        return "started"

    def _work(self):
        """Режет текущий стрим, потом по одному всё, что ждёт в очереди."""
        awake(True)
        while True:
            job = self._cur_job
            self._cfg = load_config()
            try:
                self._job(job["url"], job["who"], job.get("links"))
            except Exception as e:  # очередь не должна встать из-за одного стрима
                log(f"Ошибка: {e}")
            with self._jlock:
                if not self._queue:
                    self._running, self._cur_job = False, None
                    break
                self._cur_job = self._queue.pop(0)
                CANCEL.clear()
                self._discard = False
                self._started_at = time.time()
                self._progress = (0, "audio", "Запускаю")
            log(f"Следующий в очереди: {self._cur_job['name']}")
            self._js("onNext", self._cur_job["name"], self._cur_job["who"])
            self._js("onQueue", self.queue())
        awake(False)
        self._js("onQueue", self.queue())

    def queue(self):
        now = self._cur_job or {}
        return {"now": now.get("name"), "who": now.get("who"), "clips": bool(now.get("links")), "list": [{"id": q["id"], "name": q["name"], "who": q["who"]} for q in self._queue]}

    def _job_who(self, nick):
        """Стало известно, чей стрим режется (по ссылке это видно только после загрузки сведений о записи)."""
        if self._cur_job and nick and nick != self._cur_job["who"]:
            self._cur_job["who"] = nick
            self._js("onWho", nick)

    def queue_remove(self, i=None):
        """Убрать стрим из очереди; без номера — очистить всю."""
        with self._jlock:
            self._queue = [q for q in self._queue if i is not None and q["id"] != i]
        self._js("onQueue", self.queue())
        return self.queue()

    def start_all(self):
        """Последние стримы всех стримеров по очереди."""
        return sum(1 for ch in self._channels() if self.start(None, ch))

    def cancel(self, discard=False):
        """Остановить (готовые ролики остаются) или отменить (убрать всё, что успело нарезаться)."""
        self._discard = bool(discard)
        if getattr(self, "_cur_url", None):
            self._skip_urls.add(self._cur_url)  # слежка не начнёт этот стрим заново сама
        CANCEL.set()
        return True

    def _discard_job(self):
        import shutil
        import main
        out, work = main.CURRENT.get("out"), main.CURRENT.get("work")
        if out and os.path.isdir(out):
            try:
                to_trash(out)
            except Exception as e:
                log(f"Не смог убрать папку с роликами: {e}")
        if work and os.path.isdir(work):
            time.sleep(1.0)  # дать ffmpeg и загрузке отпустить файлы
            shutil.rmtree(work, ignore_errors=True)
        main.CURRENT.update(out=None, work=None)
        log("Нарезка отменена: всё, что успело сделаться, убрано" + (" (папка с роликами — в Корзине)." if out else "."))

    def _job(self, url, who="", links=None):
        log("Начинаю: загружаю модули нарезки…")
        self._job_beat = time.time()
        import main
        import source as src_mod
        log("Модули загружены")
        main.CURRENT["on_who"] = self._job_who
        cfg = dict(self._cfg)
        cfg["open_folder_when_done"] = False
        cfg["_who"] = who
        ok = False
        try:
            if links:
                ok = bool(main.run_clips(links, cfg))
            elif url and os.path.isfile(url):
                s = src_mod.LocalSource(url, None, cfg, WORK)
                s.work = os.path.join(WORK, s.name())
                os.makedirs(s.work, exist_ok=True)
                ok = bool(main.process(s, cfg))
            else:
                if not url and not self._channels():
                    log("Сначала добавь стримера в разделе «Стримеры».")
                    return
                if not url:
                    log("Ищу последний стрим…")
                    url = src_mod.latest_vod_url(who or (self._channels() or [cfg["channel"]])[0])
                    if not url:
                        log("У канала нет записей стримов (скрыты или удалены).")
                        return
                self._cur_url = url
                ok = bool(main.run_twitch(url, cfg))
        except Cancelled:
            if getattr(self, "_discard", False):
                self._discard_job()
            else:
                log("Остановлено. Готовые ролики остались в папке.")
        except src_mod.VodUnavailable as e:
            log(str(e))
            self._bad_vods[url] = time.time()
        except Exception as e:
            log("Ошибка: " + str(e))
            log(traceback.format_exc()[-1500:])
            log("Нажми «Сообщить о проблеме» слева внизу: лог приложится сам.")
            if url:  # слежка не должна раз за разом натыкаться на ту же ошибку
                self._bad_vods[url] = time.time()
        finally:
            self._cur_url = None
            self._js("onDone", ok, CANCEL.is_set())

    def _watched(self):
        """За кем следим. До 3.25 переключатель был один на всех: списка ещё нет — значит, за всеми."""
        chans, w = self._channels(), self._cfg.get("watch_who")
        return [c for c in chans if (w is None or c in w)] if self._cfg.get("watch_enabled") else []

    def set_watch(self, on, who=""):
        w = [c for c in self._watched() if c != who]
        if on:
            w.append(who)
        save_config({"watch_who": w, "watch_enabled": bool(w)})
        self._cfg = load_config()
        self._lwc = 0
        log(f"Слежка за стримами {who} " + ("включена" if on else "выключена"))
        return True

    # ---------- ролики ----------
    def _stream_dirs(self):
        """Папки со стримами: новые — готовые_ролики/<ник>/<номер>, старые — готовые_ролики/<имя>."""
        out = []
        esc = glob.escape  # в пути к программе могут быть [скобки]
        for d in glob.glob(os.path.join(esc(OUTPUT), "*")):
            if not os.path.isdir(d):
                continue
            if glob.glob(os.path.join(esc(d), "*.mp4")):
                out.append((None, d))
            for sub in glob.glob(os.path.join(esc(d), "*")):
                if os.path.isdir(sub) and not os.path.basename(sub).startswith(".") and glob.glob(os.path.join(esc(sub), "*.mp4")):
                    out.append((os.path.basename(d), sub))
        out.sort(key=lambda x: os.path.getmtime(x[1]), reverse=True)
        return out

    def layout_frame(self):
        """Кадр с лицом из исходника случайного недавнего ролика — для живого примера в «Картинке»."""
        import faces
        dirs = []
        for _, d in self._stream_dirs()[:8]:
            dirs += [os.path.dirname(f) for f in glob.glob(os.path.join(glob.escape(d), ".projects", "*", "faces.json"))]
        random.shuffle(dirs)
        for d in dirs[:4]:
            try:
                with open(os.path.join(d, "faces.json"), encoding="utf-8") as f:
                    scan = json.load(f)
                good = [(i, max(fr["faces"], key=lambda q: q["w"])) for i, fr in enumerate(scan["frames"]) if fr["faces"]]
                if not good:
                    continue
                good.sort(key=lambda q: -q[1]["w"])
                i, fc = random.choice(good[:max(1, len(good) // 3)])
                r = subprocess.run([ffmpeg_bin(), "-v", "error", "-ss", f"{i * faces.STEP:.2f}", "-i", os.path.join(d, "source.mp4"),
                                    "-frames:v", "1", "-vf", "scale=1280:-2", "-q:v", "3", "-f", "image2pipe", "-c:v", "mjpeg", "-"],
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW, timeout=20)
                if r.stdout:
                    return {"img": "data:image/jpeg;base64," + base64.b64encode(r.stdout).decode(), "w": scan["w"], "h": scan["h"],
                            "cx": float(fc["cx"]), "cy": float(fc["cy"])}
            except Exception:
                continue
        return None

    def glow_frame(self):
        """Кадр для примера свечения: из исходника случайного недавнего ролика (там ещё нет субтитров и эффектов)."""
        srcs = []
        for _, d in self._stream_dirs()[:8]:
            srcs += glob.glob(os.path.join(glob.escape(d), ".projects", "*", "source.mp4"))
        random.shuffle(srcs)
        best, best_score = None, -1.0
        for src in srcs[:3]:
            dur = duration(src) or 10
            for _ in range(2):
                try:
                    r = subprocess.run([ffmpeg_bin(), "-v", "error", "-ss", f"{random.uniform(0.1, 0.9) * dur:.2f}",
                                        "-i", src, "-frames:v", "1", "-vf", "scale=960:-2", "-q:v", "3",
                                        "-f", "image2pipe", "-c:v", "mjpeg", "-"], stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, creationflags=NO_WINDOW, timeout=20)
                    if not r.stdout:
                        continue
                    import cv2
                    import numpy as np
                    g = cv2.imdecode(np.frombuffer(r.stdout, np.uint8), cv2.IMREAD_GRAYSCALE)
                    share = float((g > 190).mean())  # нужны светлые места, но не весь кадр
                    score = share if share < 0.2 else max(0.0, 0.4 - share)
                except Exception:
                    continue
                if score > best_score:
                    best, best_score = r.stdout, score
        return "data:image/jpeg;base64," + base64.b64encode(best).decode() if best else None

    def recent(self, n=8, who=""):
        clips = []
        for _, d in [x for x in self._stream_dirs() if not who or (x[0] or "").lower() == who][:6]:
            clips += [f for f in glob.glob(os.path.join(glob.escape(d), "*.mp4")) if ".tmp" not in os.path.basename(f)]
        clips.sort(key=os.path.getmtime, reverse=True)
        return [self._clip(p) for p in clips[:n]]

    def _clip(self, p, failed=None):
        if failed is None:
            import notify
            failed = notify.failed()
        name = os.path.splitext(os.path.basename(p))[0]
        proj = os.path.join(os.path.dirname(p), ".projects", name, "project.json")
        return {"path": p, "name": name, "dur": duration(p), "thumb": thumb_data(p, 240),
                "editable": os.path.exists(proj), "mb": round(os.path.getsize(p) / 1048576, 1), "tg": failed.get(os.path.abspath(p), ""),
                "mark": self._mark_of(proj)}

    @staticmethod
    def _mark_of(pj):
        """Оценка ролика: 1, -1, 0 или None, если оценить нельзя (у ролика уже нет проекта)."""
        import liking
        from util import read_json
        proj = read_json(pj, None)
        return liking.of(proj) if proj and proj.get("words") else None

    def rate_clip(self, clip, y):
        """👍 или 👎 на ролике. Возвращает, сколько у этого стримера оценок."""
        import liking
        from util import read_json
        proj = read_json(os.path.join(self._proj_dir(clip), "project.json"), None)
        if not proj or not self._inside_output(clip):
            return None
        return liking.rate(proj, self._nick(clip, proj), int(y))

    def marks(self, who=""):
        import liking
        return liking.stats(who)

    def list_clips(self, who=""):
        import notify
        failed = notify.failed()
        out = []
        dirs = [x for x in self._stream_dirs() if not who or (x[0] or "").lower() == who]
        for channel, d in dirs[:30]:
            files = [f for f in glob.glob(os.path.join(glob.escape(d), "*.mp4")) if ".tmp" not in os.path.basename(f)]
            files.sort(key=lambda p: (int(os.path.splitext(os.path.basename(p))[0])
                                      if os.path.splitext(os.path.basename(p))[0].isdigit() else 10**6, p))
            out.append({
                "name": f"{channel} · стрим {os.path.basename(d)}" if channel else os.path.basename(d),
                "path": d,
                "date": time.strftime("%d.%m.%Y, %H:%M", time.localtime(os.path.getmtime(d))),
                "clips": [self._clip(p, failed) for p in files],
            })
        return out

    # ---------- удаление (в корзину Windows) ----------
    def _inside_output(self, p):
        p = os.path.abspath(p)
        root = os.path.abspath(OUTPUT)
        return p.startswith(root + os.sep) and p != root

    def delete_clip(self, clip):
        if not self._inside_output(clip) or not clip.lower().endswith(".mp4"):
            return False
        ok = to_trash(clip)
        proj = self._proj_dir(clip)
        if ok and os.path.isdir(proj):
            to_trash(proj)
        return ok

    def delete_folder(self, folder):
        if not self._inside_output(folder) or not os.path.isdir(folder):
            return False
        ok = to_trash(folder)
        parent = os.path.dirname(folder)
        try:  # если у стримера больше нет стримов — убрать и пустую папку ника
            if ok and os.path.abspath(parent) != os.path.abspath(OUTPUT) and not os.listdir(parent):
                os.rmdir(parent)
        except OSError:
            pass
        return ok

    # ---------- редактор ----------
    def _proj_dir(self, clip):
        name = os.path.splitext(os.path.basename(clip))[0]
        return os.path.join(os.path.dirname(clip), ".projects", name)

    def _nick(self, clip, proj):
        """Чей это ролик: записано в проекте, у старых — по папке готовые_ролики/<ник>/<номер>."""
        if "streamer" in proj:
            return proj["streamer"]
        p = os.path.dirname(os.path.dirname(os.path.abspath(clip)))
        return clean_nick(os.path.basename(p)) if p != os.path.abspath(OUTPUT) else ""

    def _clip_who(self, clip):
        from util import read_json
        return self._nick(clip, read_json(os.path.join(self._proj_dir(clip), "project.json"), None) or {})

    def editor_open(self, clip):
        import media
        import render
        d = self._proj_dir(clip)
        with open(os.path.join(d, "project.json"), encoding="utf-8") as f:
            proj = json.load(f)
        src = os.path.join(d, proj.get("source", "source.mp4"))
        off = proj["source_offset"]
        src_len = duration(src) or (proj.get("source_end", proj["end"]) - off)
        strip = self._filmstrip(src, d, src_len)
        wave = self._waveform(src, d)
        words = [{"i": i, "t": round(w["start"] - off, 2), "e": round(w["end"] - off, 2), "text": w["text"],
                  "mute": bool(w.get("mute"))} for i, w in enumerate(proj.get("words") or [])]
        bg = proj.get("bg") or {}
        who = self._nick(clip, proj)
        base = for_streamer(self._cfg, who)
        import link
        return {
            "streamer": who, "icons": link.BUILTIN + self.my_icons(),
            "clip": clip, "mark": __import__("liking").of(proj), "name": proj.get("name"), "src_len": round(src_len, 2), "offset": off,
            "start": round(proj["start"] - off, 2), "end": round(proj["end"] - off, 2),
            "cuts": [[round(a - off, 2), round(b - off, 2)] for a, b in proj.get("cuts") or []],
            "hook": [round(proj["hook"][0] - off, 2), round(proj["hook"][1] - off, 2)] if proj.get("hook") else None,
            "part": proj.get("part"),
            "chat": [{"i": i, "t": round(c[0] - off, 2), "nick": str(c[1])[:16], "msg": str(c[2])[:60],
                      "off": i in set(proj.get("chat_off") or [])} for i, c in enumerate(proj.get("chat") or [])],
            "chat_on": proj.get("chat_on") if proj.get("chat_on") is not None else bool(base.get("chat_overlay", True)),
            "cfg": {k: v for k, v in render.clip_cfg(proj, base).items() if k in render.MONTAGE}, "frame": proj.get("frame") or {"mode": "auto"},
            "words": words, "bg_note": bg.get("note", ""), "bg_path": bg.get("path", ""), "bg_prev": self._bg_prev(bg), "layout": proj.get("layout") or "face",
            "src_url": media.url(src), "clip_url": media.url(clip, int(os.path.getmtime(clip))),
            "strip": strip, "wave": wave, "bgs": self._bg_choices(who),
            "telegram": __import__("notify").ready(self._cfg),
            "range": self._fmt_range(off, proj.get("source_end", off + src_len)),
        }

    @staticmethod
    def _bg_prev(bg):
        """Чем показать нынешний фон в предпросмотре: видео сцены с шариками или кадр своего видео."""
        for k, v in __import__("balls").SCENES.items():
            if bg.get("note") == "шарики: " + v[1]:
                return f"balls/{k}.webm"
        return thumb_data(bg["path"], 540, 3) if bg.get("path") and os.path.exists(bg["path"]) else None

    def editor_look(self, clip, cfg):
        """Для предпросмотра в редакторе: где вебка, как камера следит за лицом при этих настройках, раскладка «вебка и игра»."""
        import render
        d = self._proj_dir(clip)
        with open(os.path.join(d, "project.json"), encoding="utf-8") as f:
            proj = json.load(f)
        scan, found = render.look(d, os.path.join(d, proj.get("source", "source.mp4")), for_streamer(self._cfg, self._nick(clip, proj)))
        c = {**for_streamer(self._cfg, self._nick(clip, proj)), **self._clean(cfg or {}, render.MONTAGE)}
        auto = render.plan({**proj, "frame": None}, c, scan, found)["mode"]
        p = render.plan({**proj, "frame": {"mode": "face"}}, c, scan, found)
        w, h, keys = p["top"]
        return {"w": scan["w"], "h": scan["h"], "found": bool(found) and not found.get("weak"), "auto": auto, "mix": self._mix_look(render, proj, c, scan, found), "game": render.game_start(c, found, scan["w"], scan["h"]),
                "face": {"w": w, "h": h, "keys": [[round(float(v), 2) for v in k] for k in keys]}}

    @staticmethod
    def _mix_look(render, proj, c, scan, found):
        """Раскладка, которая меняется вместе со стримом: рамки и время, когда вебка в углу. None — в этом ролике она не меняется."""
        p = render.plan({**proj, "frame": {"mode": "mix"}}, c, scan, found)
        if p["mode"] != "mix" or not .03 < render.cam_share(proj, found) < .97:
            return None
        g = render.mix_boxes(c, found, scan["w"], scan["h"], p["top_h"])
        return {"spans": p["spans"], "top": g["top"], "bot": g["bot"]}

    def editor_save(self, clip, cfg, frame):
        """«Делать так все новые ролики»: в раздел стримера, если у него свои настройки, иначе в общие. Рамки вебки и игры — всегда стримеру."""
        import render
        with open(os.path.join(self._proj_dir(clip), "project.json"), encoding="utf-8") as f:
            proj = json.load(f)
        who, new = self._nick(clip, proj), self._clean(cfg or {}, render.MONTAGE)
        fr = self._clean_frame(frame or {})
        if who in self._channels():
            if fr["mode"] == "game" and fr.get("top") and fr.get("bot"):
                scan, _ = render.look(self._proj_dir(clip), os.path.join(self._proj_dir(clip), proj.get("source", "source.mp4")), self._cfg)
                self._save_profile(who, game_frame={"sw": scan["w"], "sh": scan["h"], "top_h": fr.get("top_h", 700),
                                                    **{k: {"w": fr[k]["w"], "keys": fr[k]["keys"][:1]} for k in ("top", "bot")}})
            if self._profile(who).get("own"):
                self._save_profile(who, cfg={**(self._profile(who).get("cfg") or {}), **new})
                return who
        save_config(new)
        self._cfg = load_config()
        return ""

    def montage_defaults(self, who=""):
        """Общие настройки монтажа — кнопка «Как в настройках» в редакторе."""
        import render
        self._cfg = load_config()
        c = for_streamer(self._cfg, who)
        return {k: c[k] for k in render.MONTAGE if k in c}

    @staticmethod
    def _clean_frame(fr):
        """Раскладка кадра из редактора."""
        mode = fr.get("mode") if fr.get("mode") in ("auto", "face", "hand", "game", "mix") else "auto"
        out = {"mode": mode}
        for k in {"hand": ("top",), "game": ("top", "bot")}.get(mode, ()):
            p = fr.get(k) or {}
            keys = [[round(float(v), 2) for v in q[:3]] for q in p.get("keys") or []][:200]
            if keys and float(p.get("w") or 0) > 0:
                out[k] = {"w": round(float(p["w"]), 1), "keys": sorted(keys)}
        if mode == "game" and fr.get("top_h"):
            out["top_h"] = min(1400, max(400, int(float(fr["top_h"]))))
        return out if mode != "hand" or "top" in out else {"mode": "face"}

    def _fmt_range(self, a, b):
        f = lambda t: f"{int(t) // 3600}:{int(t) % 3600 // 60:02d}:{int(t) % 60:02d}"
        return f"{f(a)} – {f(b)}"

    def _filmstrip(self, src, d, src_len, n=16):
        out = os.path.join(d, "strip.jpg")
        if not os.path.exists(out):
            subprocess.run([ffmpeg_bin(), "-y", "-v", "error", "-i", src, "-vf",
                            f"fps={n / max(src_len, 1):.4f},scale=-2:72,tile={n}x1", "-frames:v", "1", "-q:v", "5", out],
                           creationflags=NO_WINDOW, timeout=120)
        if not os.path.exists(out):
            return None
        with open(out, "rb") as f:
            return "data:image/jpeg;base64," + base64.b64encode(f.read()).decode()

    def _waveform(self, src, d, bins=600):
        cache = os.path.join(d, "wave.json")
        if os.path.exists(cache):
            with open(cache, encoding="utf-8") as f:
                return json.load(f)
        import numpy as np
        raw = subprocess.run([ffmpeg_bin(), "-v", "error", "-i", src, "-ac", "1", "-ar", "4000", "-f", "s16le", "-"],
                             stdout=subprocess.PIPE, creationflags=NO_WINDOW, timeout=120).stdout
        a = np.abs(np.frombuffer(raw, np.int16).astype(np.float32))
        if not len(a):
            return []
        chunks = np.array_split(a, bins)
        v = np.array([c.max() if len(c) else 0 for c in chunks])
        v = (v / (np.percentile(v, 98) + 1e-6)).clip(0, 1)
        res = [round(float(x), 3) for x in v]
        with open(cache, "w", encoding="utf-8") as f:
            json.dump(res, f)
        return res

    @staticmethod
    def _cfg_raw_keys():
        from util import read_json
        return list((read_json(os.path.join(ROOT, "config.json"), {}) or {}).keys())

    def _bg_choices(self, who=""):
        out = [{"id": "keep", "label": "Как сейчас", "kind": "keep"}, {"id": "random", "label": "Случайный", "kind": "random"}]
        for k, v in __import__("balls").SCENES.items():
            out.append({"id": "balls:" + k, "label": v[1], "kind": "balls", "thumb": f"balls/{k}.jpg"})
        for f in self._bg_files(who)[:24]:
            out.append({"id": "file:" + f, "label": os.path.splitext(os.path.basename(f))[0], "kind": "file",
                        "thumb": thumb_data(f, 200, 3)})
        return out

    def editor_pauses(self, clip, start, end, max_pause=None):
        """Кнопка «Убрать паузы» в редакторе: вырезы пауз для текущих границ (время от начала исходника)."""
        import pauses
        d = self._proj_dir(clip)
        with open(os.path.join(d, "project.json"), encoding="utf-8") as f:
            proj = json.load(f)
        off = proj["source_offset"]
        cfg = for_streamer(load_config(), self._nick(clip, proj))
        cuts = pauses.find_cuts(os.path.join(d, proj.get("source", "source.mp4")), off, proj.get("words"),
                                off + float(start), off + float(end), float(max_pause or cfg.get("max_pause", 0.5)))
        return [[round(a - off, 2), round(b - off, 2)] for a, b in cuts]

    def editor_render(self, clip, edit):
        if getattr(self, "_edit_job", None) and self._edit_job.is_alive():
            return False
        self._edit_job = threading.Thread(target=self._editor_job, args=(clip, edit), daemon=True)
        self._edit_job.start()
        return True

    def _editor_job(self, clip, edit):
        import random as rnd
        import render
        CANCEL.ignore()
        try:
            d = self._proj_dir(clip)
            pj = os.path.join(d, "project.json")
            with open(pj, encoding="utf-8") as f:
                proj = json.load(f)
            off = proj["source_offset"]
            proj["start"] = off + float(edit["start"])
            proj["end"] = off + float(edit["end"])
            proj["cuts"] = [[off + float(a), off + float(b)] for a, b in edit.get("cuts", []) if float(b) - float(a) > 0.1]
            if "hook" in edit:
                h = edit.get("hook")
                proj["hook"] = [off + float(h[0]), off + float(h[1])] if h else None
            if "chat_on" in edit:
                proj["chat_on"] = bool(edit["chat_on"])
            if "chat_off" in edit:
                proj["chat_off"] = sorted({int(i) for i in edit["chat_off"]})
            for w in edit.get("words", []):
                i = int(w["i"])
                if 0 <= i < len(proj["words"]):
                    proj["words"][i]["text"] = str(w["text"])[:60]
                    proj["words"][i]["mute"] = bool(w["mute"])
            if edit.get("cfg"):
                proj["cfg"] = {**(proj.get("cfg") or {}), **self._clean(edit["cfg"], render.MONTAGE)}
            if edit.get("frame"):
                proj["frame"] = self._clean_frame(edit["frame"])
            choice = edit.get("bg", "keep")
            if choice == "random":
                proj["bg"] = None
            elif choice.startswith("balls:"):
                proj["bg"] = {"path": None, "balls": choice[6:]}  # нарисует или возьмёт готовое при сборке
            elif choice.startswith("file:") and os.path.exists(choice[5:]):
                f = choice[5:]
                dur = max(1.0, duration(f) - (proj["end"] - proj["start"]) - 1)
                proj["bg"] = {"path": f, "offset": rnd.uniform(0, dur) if dur > 1 else 0.0,
                              "note": "фон: " + os.path.basename(f)}
            with open(pj, "w", encoding="utf-8") as f:
                json.dump(proj, f, ensure_ascii=False, indent=1)
            self._js("onEditorStatus", "Пересобираю ролик…")
            proj["streamer"] = self._nick(clip, proj)
            with open(pj, "w", encoding="utf-8") as f:
                json.dump(proj, f, ensure_ascii=False, indent=1)
            render.render_project(d, for_streamer(load_config(), proj["streamer"]), clip)
            import media
            self._js("onEditorDone", True, media.url(clip, int(time.time())), clip)
        except Exception as e:
            log("Редактор: " + str(e))
            log(traceback.format_exc()[-1200:])
            self._js("onEditorDone", False, str(e)[:300], clip)

    def telegram_send(self, clip):
        def work():
            import notify
            CANCEL.ignore()
            try:
                if notify.send_file_now(load_config(), clip, self._clip_who(clip)):
                    self._js("toast", "Отправил в Telegram", "ok")
                elif os.path.getsize(clip) > notify.TG_LIMIT:
                    self._js("toast", "Ролик тяжелее 50 МБ, бот в Telegram такие не принимает", "error")
                else:
                    self._js("toast", "Не отправилось, подробности в логе", "error")
            except Exception as e:
                self._js("toast", "Telegram: " + str(e), "error")
        threading.Thread(target=work, daemon=True).start()
        return True

    def _tg_state(self):
        import notify
        cfg = self._cfg
        return {"enabled": bool(cfg.get("telegram_enabled")), "connected": notify.ready(cfg), "mode": notify.mode(cfg),
                "has_relay": bool(notify.relay_url(cfg)), "code": cfg.get("telegram_code", "")}

    def telegram_setup(self, token):
        import notify
        res = notify.telegram_setup(token)
        self._cfg = load_config()
        return res

    def telegram_relay(self, code):
        """Подключение к общему боту по коду из него."""
        import notify
        res = notify.relay_setup(code, load_config())
        self._cfg = load_config()
        return res

    def telegram_relay_bot(self):
        import notify
        return notify.relay_bot(self._cfg)

    def telegram_mode(self, m):
        save_config({"telegram_mode": "own" if m == "own" else "relay"})
        self._cfg = load_config()
        return self._tg_state()

    def telegram_toggle(self, on):
        save_config({"telegram_enabled": bool(on)})
        self._cfg = load_config()
        return True

    def open_url(self, url):
        import webbrowser
        if str(url).startswith("https://"):
            webbrowser.open(url)
        return True

    def _news(self):
        """Колокольчик «Что нового»: список из news.json (новые сверху) и сколько ещё не прочитано."""
        from util import read_json
        items = read_json(os.path.join(APP_DIR, "news.json"), None) or []
        ids = [x["id"] for x in items]
        seen = self._cfg.get("news_seen")
        return {"items": items, "unread": ids.index(seen) if seen in ids else len(ids)}

    def news_seen(self):
        items = self._news()["items"]
        if items:
            save_config({"news_seen": items[0]["id"]})
            self._cfg = load_config()
        return True

    def report(self, text, shots, with_log):
        """Кнопка «Сообщить о проблеме»."""
        import report
        try:
            res = report.send(text, shots, bool(with_log), app_version(), lambda i, n: self._js("onRep", i, n))
        except Exception as e:
            res = {"ok": False, "error": f"Не отправилось: {str(e)[:150]}"}
        log("Сообщение о проблеме отправлено." if res["ok"] else "Сообщение о проблеме: " + res["error"])
        return res

    def twitch_keys(self, cid, secret):
        import twitch_api
        res = twitch_api.check(cid.strip(), secret.strip(), self._cfg.get("channel", ""))
        if res.get("ok"):
            save_config({"twitch_client_id": cid.strip(), "twitch_client_secret": secret.strip()})
            self._cfg = load_config()
        return res

    # ---------- фоны ----------
    def _bg_files(self, who=None):
        import render
        return sorted(render.folder_backgrounds(self._bg_dir(who)), key=lambda p: os.path.basename(p).lower())

    def list_bgs(self):
        res = []
        for f in self._bg_files():
            try:
                size = os.path.getsize(f) / 1e6
            except OSError:
                size = 0
            res.append({"path": f, "name": os.path.basename(f), "dur": duration(f), "mb": round(size),
                        "thumb": thumb_data(f, 360, 3)})
        return res

    def add_bg_dialog(self):
        import webview
        try:
            ft = ("Видео (*.mp4;*.mov;*.mkv;*.webm;*.avi;*.m4v)", "Все файлы (*.*)")
            dlg = getattr(webview, "FileDialog", None)
            kind = dlg.OPEN if dlg else webview.OPEN_DIALOG
            files = self._window.create_file_dialog(kind, allow_multiple=True, file_types=ft)
        except Exception as e:
            log(f"Окно выбора файлов: {e}")
            files = None
        if files:
            self.add_bgs(list(files))
        return bool(files)

    def add_bgs(self, files):
        files = [f for f in files if f and f.lower().endswith(VIDEO_EXT)]
        if not files:
            self._js("toast", "Нужны видеофайлы: mp4, mov, mkv, webm…", "warn")
            return 0
        self._js("toast", f"Копирую {len(files)} видео…", "info")
        to = self._bg_dir() or BACKGROUNDS
        os.makedirs(to, exist_ok=True)

        def work():
            n = 0
            for f in files:
                dst = os.path.join(to, os.path.basename(f))
                try:
                    if os.path.abspath(f) != os.path.abspath(dst):
                        shutil.copy2(f, dst)
                    n += 1
                except Exception as e:
                    log(f"Не скопировал {f}: {e}")
            self._js("onBgAdded", n)
        threading.Thread(target=work, daemon=True).start()
        return len(files)

    def add_bg_url(self, url, minutes=10):
        """Фон по ссылке (YouTube и т.п.): видео без звука, до 1080p; 10 / 30 минут или целиком.
        Кусок качаем обычной быстрой закачкой и останавливаем, когда набрали нужные минуты,
        потом аккуратно отрезаем ровно по времени (так в разы быстрее, чем частичная закачка через ffmpeg)."""
        url = (url or "").strip()
        if not url.startswith("http"):
            return {"ok": False, "error": "Вставь ссылку вида https://www.youtube.com/watch?v=…"}
        try:
            minutes = int(minutes)
        except (TypeError, ValueError):
            minutes = 10
        save_config({"yt_minutes": minutes})
        limit = minutes * 60 if minutes > 0 else 0
        to = self._bg_dir() or BACKGROUNDS

        class Enough(Exception):
            pass

        def work():
            import re as _re
            import yt_dlp
            last = {"p": -1}
            want = {"bytes": 0}

            def hook(d):
                if d.get("status") != "downloading":
                    return
                got = d.get("downloaded_bytes", 0)
                tot = want["bytes"] or d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                p = min(99, int(got * 100 / tot)) if tot else -1
                if p >= 0 and p != last["p"]:
                    last["p"] = p
                    self._js("onBgProgress", p)
                if want["bytes"] and got >= want["bytes"]:
                    raise Enough()
            tmp = None
            try:
                self._js("onBgProgress", 1)
                info, base = yt.extract(url, yt.options())
                title = info.get("title") or "фон"
                lic = info.get("license") or ""
                cc = "creative commons" in lic.lower()
                name = _re.sub(r'[<>:"/\\|?*]+', "", title)[:70].strip() or "фон"
                dur = float(info.get("duration") or 0)
                # видео без звука, до 1080p, обычный файл (не поток) — лучше mp4/h264
                def proto(f):
                    return str(f.get("protocol") or str(f.get("url", "")).split(":")[0])

                allf = info.get("formats") or [info]
                fmts = [f for f in allf if f.get("vcodec") != "none" and f.get("acodec") in (None, "none")
                        and (f.get("height") or 0) <= 1080 and proto(f).startswith("http") and "dash" not in proto(f)]
                if not fmts:
                    fmts = [f for f in allf if f.get("vcodec") != "none" and (f.get("height") or 0) <= 1080
                            and proto(f).startswith("http")]
                if not fmts:
                    raise RuntimeError("не нашёл подходящего видео без звука до 1080p")
                fmts.sort(key=lambda f: ((f.get("height") or 0), f.get("ext") == "mp4",
                                         str(f.get("vcodec", "")).startswith("avc"), f.get("tbr") or 0))
                fmt = fmts[-1]
                ext = fmt.get("ext") or "mp4"
                part = limit and dur > limit + 60
                if part:
                    size = fmt.get("filesize") or fmt.get("filesize_approx") or \
                        ((fmt.get("tbr") or 3000) * 1000 / 8 * dur)
                    want["bytes"] = int(size * (limit / dur) * 1.12 + 3 * 1048576)
                tmp = os.path.join(WORK, f"_yt_{info.get('id', 'x')}.{ext}")
                for f in (tmp, tmp + ".part"):
                    if os.path.exists(f):
                        os.remove(f)
                os.makedirs(WORK, exist_ok=True)
                opts = dict(base, format=fmt.get("format_id") or "best", outtmpl=tmp, progress_hooks=[hook],
                            http_chunk_size=10 * 1048576, continuedl=False,
                            ffmpeg_location=os.path.dirname(ffmpeg_bin()))
                try:
                    with yt_dlp.YoutubeDL(opts) as y:
                        y.download([url])
                except Exception as e:
                    if not (want["bytes"] and ("Enough" in repr(e) or os.path.exists(tmp + ".part"))):
                        raise
                src = tmp if os.path.exists(tmp) else tmp + ".part"
                if not os.path.exists(src):
                    raise RuntimeError("файл не скачался")
                self._js("onBgProgress", 99)
                out = os.path.join(to, name + ".mp4")
                k = 2
                while os.path.exists(out):
                    out = os.path.join(to, f"{name} ({k}).mp4")
                    k += 1
                os.makedirs(to, exist_ok=True)
                cut = ["-t", str(limit)] if part else []
                subprocess.run([ffmpeg_bin(), "-v", "error", "-y", "-i", src, *cut, "-map", "0:v:0", "-c", "copy",
                                "-an", "-movflags", "+faststart", out], check=True, creationflags=NO_WINDOW,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                mins = int(min(dur, limit) // 60) if part else int(dur // 60)
                self._js("onBgUrlDone", {"ok": True, "title": title, "cc": cc, "license": lic, "minutes": mins})
            except Exception as e:
                msg = str(e)
                if isinstance(e, subprocess.CalledProcessError):
                    msg = "не получилось сохранить видео: " + (e.stderr or b"").decode("utf-8", "replace")[-200:]
                elif yt.bot(msg):
                    yt.update_soon(force=True)
                    msg = yt.BOT_HELP + "\n• или скачай видео сам и перетащи файл в этот блок."
                self._js("onBgUrlDone", {"ok": False, "error": msg[:600]})
            finally:
                for f in ([tmp, tmp + ".part"] if tmp else []):
                    try:
                        if os.path.exists(f):
                            os.remove(f)
                    except OSError:
                        pass
        threading.Thread(target=work, daemon=True).start()
        return {"ok": True}

    def delete_bg(self, path):
        if os.path.dirname(os.path.abspath(path)).startswith(os.path.abspath(BACKGROUNDS)):  # только в Корзину
            if to_trash(path):
                return True
            log(f"Не удалил: {os.path.basename(path)}")
        return False

    # подготовка запаса шариков: по одному видео в отдельном процессе с низким приоритетом
    def prep_state(self):
        import balls
        on = [k for k in balls.SCENES if k in all_balls(self._cfg)]
        left = balls.missing(on)
        total = sum(balls.need(k) for k in on)
        p = self._prep
        eta = None
        if p["speed"]:
            eta = max(0, int(p["speed"] * (len(left) - (p["frac"] if p["proc"] else 0))))
        return {"on": bool(self._cfg.get("balls_prepare")), "done": total - len(left), "total": total, "frac": p["frac"] if p["proc"] and left else 0,
                "paused": p["paused"], "error": p["fails"] >= 3, "eta": eta, "ready": [k for k in balls.SCENES if not balls.missing([k])]}

    def prep_toggle(self, on):
        """Кнопка «Подготовить заранее» / «Остановить». Помнится: после перезапуска программа сама доделает начатое."""
        save_config({"balls_prepare": bool(on)})
        self._cfg = load_config()
        self._prep["fails"] = 0
        pr = self._prep["proc"]
        if not on and pr:
            try:
                pr.kill()
            except OSError:
                pass
        self._prep["wake"].set()
        return self.prep_state()

    def _busy(self):
        e = getattr(self, "_edit_job", None)
        return bool(self._running or e and e.is_alive())

    def _prep_loop(self):
        import balls
        p = self._prep
        try:
            balls.cleanup(0)  # при запуске ничего не рисуется — недорисованное можно стереть
        except Exception:
            pass
        def pause(on):
            p["paused"] = on
            try:
                if on:
                    open(balls.pause_flag(), "w").close()
                elif os.path.exists(balls.pause_flag()):
                    os.remove(balls.pause_flag())
            except OSError as e:
                log(f"Подготовка шариков: {str(e)[:150]}")

        while True:
            pr = None
            p["wake"].wait(5)
            p["wake"].clear()
            try:
                cfg = load_config()
                todo = balls.missing([k for k in balls.SCENES if k in all_balls(cfg)]) if cfg.get("balls_prepare") else []
                if not todo or self._busy() or p["fails"] >= 3:
                    if p["paused"] != bool(todo and self._busy()):
                        p["paused"] = bool(todo and self._busy())
                        self._js("onPrep", self.prep_state())
                    continue
                name, v = todo[0]
                t0, idle = time.time(), 0.0
                pause(False)
                pr = subprocess.Popen([sys.executable, os.path.join(APP_DIR, "balls.py"), name, str(v)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, text=True, creationflags=NO_WINDOW | (0x4000 if os.name == "nt" else 0))
                p.update(proc=pr, frac=0.0)
                self._js("onPrep", self.prep_state())

                def read(out=pr.stdout):
                    for ln in out:
                        if ln.startswith("@@"):
                            p["frac"] = float(ln[2:])
                threading.Thread(target=read, daemon=True).start()
                shown = 0
                while pr.poll() is None:
                    time.sleep(.5)
                    busy = self._busy()
                    if busy != p["paused"]:  # идёт нарезка — ждём, чтобы ей не мешать
                        pause(busy)
                        self._js("onPrep", self.prep_state())
                    if p["paused"]:
                        idle += .5
                    elif time.time() - shown > 2:
                        shown = time.time()
                        self._js("onPrep", self.prep_state())
                if pr.returncode == 0:
                    p["speed"] = time.time() - t0 - idle
                    p["fails"] = 0
                elif load_config().get("balls_prepare"):
                    p["fails"] += 1
                    if p["fails"] == 3:
                        log("Шарики заранее не рисуются — нарисую по ходу монтажа. Пришли эту строку создателю программы.")
                    if not self._busy():
                        balls.cleanup(0)
                elif not self._busy():
                    balls.cleanup(0)
                p.update(proc=None, frac=0.0, paused=False)
                self._js("onPrep", self.prep_state())
                p["wake"].set()
            except Exception as e:
                if pr and pr.poll() is None:
                    pr.kill()
                p.update(proc=None, frac=0.0, paused=False)
                log(f"Подготовка шариков: {str(e)[:150]}")
                time.sleep(20)

    def speed_info(self):
        """Для индикатора скорости: видеокарта, последнее измерение и сколько шариков ещё не готово."""
        from util import encoder, has_nvidia, read_json, render_parallel
        import balls
        return {"gpu": encoder() != "libx264", "nvidia": bool(has_nvidia()), "parallel": render_parallel(), "last": read_json(os.path.join(WORK, "speed.json"), None),
                "balls_left": len(balls.missing([k for k in (for_streamer(self._cfg, self._who).get("balls") or []) if k in balls.SCENES])), "own": len(self._bg_files())}

    def set_balls(self, names, who=None):
        """Галочки сцен с шариками на вкладке «Фоны»."""
        import balls
        on = [k for k in balls.SCENES if k in (names or [])]
        who = self._who if who is None else who
        if self._bg_dir(who):
            self._save_profile(who, balls=on)
        else:
            save_config({"balls": on})
            self._cfg = load_config()
        self._prep["wake"].set()
        return self.prep_state()

    def bg_options(self, mode, animations):
        save_config({"background": mode, "animations": list(animations)})
        self._cfg = load_config()
        return True

    # ---------- настройки ----------
    INTS = {"clips_per_stream", "min_clip_seconds", "max_clip_seconds", "chat_delay_seconds", "top_height",
            "subtitle_size", "watch_interval_minutes", "project_keep_days", "target_mb", "speaker_speed",
            "subtitle_words", "subtitle_offset", "subtitle_outline", "chat_size", "chat_rows", "chat_bg", "chat_max", "glow", "clarity",
            "link_size", "link_x", "link_y", "link_outline", "link_text_fade", "link_icon_fade",
            "note_size", "note_outline", "note_fade", "note_angle", "note_x", "note_y", "note_secs"}
    FLOATS = {"end_padding_seconds", "top_zoom", "max_pause", "chat_seconds"}
    BOOLS = {"deep_pick", "subtitle_uppercase", "mute_swears", "notify_windows", "use_viewer_clips", "cut_pauses", "speaker_switch", "hook_enabled",
             "chat_overlay", "parts_enabled", "telegram_commands", "zoom_moments", "link_on", "note_on", "note_upper"}

    ONE_OF = {"note_font": ("arial", "black", "impact", "comic", "script", "mono"), "note_style": ("plain", "plate"), "note_align": ("left", "center", "right"),
              "note_pos": ("top", "seam", "bottom", "middle"), "note_when": ("all", "start", "end")}

    @classmethod
    def _clean(cls, data, keys):
        """Значения настроек из окна: приводим к нужному виду, непонятные пропускаем."""
        import re
        self_one = cls.ONE_OF
        new = {}
        for k in keys:
            if k not in data:
                continue
            v = data[k]
            try:
                if k in cls.INTS:
                    v = int(round(float(v)))
                elif k in cls.FLOATS:
                    v = round(float(v), 2)
                elif k in cls.BOOLS:
                    v = bool(v)
                elif k == "smooth":
                    v = "strong" if v == "strong" else "off"
                elif k == "variety":
                    v = v if v in ("off", "some", "max") else "some"
                elif k == "game_layout":
                    v = v if v in ("off", "on") else "auto"
                elif k in ("subtitle_color", "subtitle_highlight", "link_color", "link_outline_color", "note_color", "note_outline_color", "note_plate_color"):
                    v = str(v).strip().lstrip("#").upper()
                    if not re.fullmatch(r"[0-9A-F]{6}", v):
                        continue
                elif k == "chat_pos":
                    if v not in ("lb", "rb", "lt", "rt"):
                        continue
                elif k == "link_pos":
                    v = v if v in ("top", "bottom") else "seam"
                elif k in self_one:
                    if v not in self_one[k]:
                        continue
                elif k == "note_text":
                    v = str(v).replace("\r", "")[:200]
                elif k == "link_style":
                    v = "plate" if v == "plate" else "plain"
                elif k == "channel":
                    v = str(v).strip().lower().rstrip("/").split("/")[-1].lstrip("@")
                elif k == "channels":
                    raw = v if isinstance(v, list) else re.split(r"[\s,;]+", str(v))
                    v = []
                    for c in raw:
                        c = str(c).strip().lower().rstrip("/").split("/")[-1].lstrip("@")
                        if c and c not in v:
                            v.append(c)
                else:
                    v = str(v).strip()
            except (TypeError, ValueError):
                continue
            new[k] = v
        return new

    def save_settings(self, data, who=None):
        who = self._who if who is None else who
        if who:  # открыт раздел стримера: его настройки — ему, остальное не трогаем
            new = self._clean(data, self._own_keys())
            if new.get("min_clip_seconds", 0) >= new.get("max_clip_seconds", 999):
                new["min_clip_seconds"] = max(5, new["max_clip_seconds"] - 5)
            if self._profile(who).get("own"):
                self._save_profile(who, cfg={**(self._profile(who).get("cfg") or {}), **new})
            return self.section(who)
        new = self._clean(data, SETTING_KEYS)
        if not new.get("channel"):
            new.pop("channel", None)
        if new.get("min_clip_seconds", 0) >= new.get("max_clip_seconds", 999):
            new["min_clip_seconds"] = max(5, new["max_clip_seconds"] - 5)
        save_config(new)
        self._cfg = load_config()
        return self.init()

    # ---------- поделиться настройками ----------
    def _dialog(self, save_as=None):
        """Окно Windows «Открыть» или «Сохранить как» для файла настроек. Возвращает путь или None."""
        import webview
        ft = ("Настройки StreamClipper (*.json)",)
        d = getattr(webview, "FileDialog", None)
        if save_as:
            r = self._window.create_file_dialog(d.SAVE if d else webview.SAVE_DIALOG, save_filename=save_as, file_types=ft)
        else:
            r = self._window.create_file_dialog(d.OPEN if d else webview.OPEN_DIALOG, allow_multiple=False, file_types=ft)
        return (r if isinstance(r, str) else r[0]) if r else None

    def settings_export(self, data=None, who=None):
        """Экспорт открытых настроек (общих или стримера) в файл. data — то, что сейчас на экране, даже если ещё не сохранено."""
        import share
        who = self._who if who is None else who
        self._cfg = load_config()
        c = {**for_streamer(self._cfg, who), **self._clean(data or {}, share.keys())}
        try:
            path = self._dialog("StreamClipper настройки" + (f" {who}" if who else "") + ".json")
            if not path:
                return {"ok": False}
            if not path.lower().endswith(".json"):
                path += ".json"
            with open(path, "w", encoding="utf-8") as f:
                f.write(share.pack(c, app_version(), who))
        except Exception as e:
            log(f"Экспорт настроек: {e}")
            return {"ok": False, "error": "Не получилось сохранить файл. Попробуй другую папку, например «Загрузки»"}
        log(f"Настройки сохранены в файл: {os.path.basename(path)}")
        return {"ok": True, "file": os.path.basename(path), "path": path}

    def settings_pick(self, who=None):
        """Импорт, шаг 1: выбрать файл и показать, что в нём. Ничего ещё не меняем."""
        import share
        who = self._who if who is None else who
        self._cfg = load_config()
        try:
            path = self._dialog()
            if not path:
                return {"ok": False}
            with open(path, "rb") as f:
                got = share.unpack(f.read(share.MAX_FILE + 1), self._clean, self.BOOLS)
        except share.BadFile as e:
            return {"ok": False, "error": str(e)}
        except Exception as e:
            log(f"Импорт настроек: {e}")
            return {"ok": False, "error": "Не получилось открыть файл"}
        self._import = got
        cur, new = for_streamer(self._cfg, who), got["settings"]
        words = share.join_words(cur.get("subtitle_dictionary"), new.get("subtitle_dictionary"))
        n = sum(new[k] != cur.get(k) for k in new if k not in ("subtitle_dictionary", "link_text", "note_text")) + bool(got["icon"])
        texts = [new[k] for k in ("link_text", "note_text") if new.get(k) and new[k] != cur.get(k)]
        return {"ok": True, "name": got["name"], "changes": n, "words": len(words) > len(cur.get("subtitle_dictionary") or ""),
                "text": " · ".join(" ".join(t.split()) for t in texts),
                "balls": bool(got["balls"] is not None and (not who or self._profile(who).get("own_bg")) and got["balls"] != list(cur.get("balls") or [])),
                "turn_on": bool(who and not self._profile(who).get("own")),
                "own": [c for c in self._channels() if self._profile(c).get("own")] if not who else []}

    def settings_apply(self, take_text=False, who=None):
        """Импорт, шаг 2: применить выбранный файл. Прежние настройки запоминаем, чтобы можно было вернуть."""
        import link
        import share
        who = self._who if who is None else who
        got, self._import = getattr(self, "_import", None), None
        if not got:
            return None
        self._cfg = load_config()
        cur, p = for_streamer(self._cfg, who), self._profile(who)
        new = dict(got["settings"])
        if not take_text:
            new.pop("link_text", None)
            new.pop("note_text", None)
        if "subtitle_dictionary" in new:
            new["subtitle_dictionary"] = share.join_words(cur.get("subtitle_dictionary"), new["subtitle_dictionary"])
        if got["icon"]:
            try:
                new["link_icon"] = link.add_icon(got["icon"])
            except Exception as e:
                log(f"Значок из файла не открылся: {str(e)[:100]}")
        ks = share.keys()
        undo = {"who": who, "settings": {k: self._cfg[k] for k in ks if k in self._cfg}, "balls": list(self._cfg.get("balls") or []), "profile": p}
        save_config({"import_undo": undo})
        if who:
            self._save_profile(who, own=True, cfg={**{k: cur[k] for k in ks if k in cur}, **new},
                               **({"balls": got["balls"]} if p.get("own_bg") and got["balls"] is not None else {}))
        else:
            save_config({**new, **({"balls": got["balls"]} if got["balls"] is not None else {})})
            self._cfg = load_config()
        self._prep["wake"].set()
        log("Настройки загружены из файла" + (f" для {who}" if who else ""))
        return self.section(who)

    def settings_undo(self):
        """Вернуть настройки, которые были до импорта."""
        u = load_config().get("import_undo")
        if not u:
            return None
        if u["who"]:
            now, old = self._profile(u["who"]), u["profile"]
            back = {k: old.get(k) for k in ("own", "cfg", "balls")}
            self._save_profile(u["who"], **{**now, **back})
            ps = load_config()["profiles"]
            ps[u["who"]] = {k: v for k, v in ps[u["who"]].items() if v is not None}
            save_config({"profiles": ps})
        else:
            save_config({**u["settings"], "balls": u["balls"]})
        remove_config_keys(["import_undo"])
        self._cfg = load_config()
        self._prep["wake"].set()
        return self.section(u["who"])

    def _startup_lnk(self):
        return os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu", "Programs",
                            "Startup", "StreamClipper.lnk")

    def _autostart_on(self):
        return os.name == "nt" and os.path.exists(self._startup_lnk())

    def set_autostart(self, on):
        if os.name != "nt":
            return False
        lnk = self._startup_lnk()
        if on:
            exe = os.path.join(ROOT, "StreamClipper.exe")
            if os.path.exists(exe):
                target, args = exe, "--minimized"
            else:
                target, args = sys.executable, f'"{os.path.join(APP_DIR, "gui.py")}" --minimized'
            ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK);"
                  "$s.TargetPath=$env:TGT;$s.Arguments=$env:ARGS;$s.WorkingDirectory=$env:WD;"
                  "$s.IconLocation=$env:ICO;$s.Save()")
            env = dict(os.environ, LNK=lnk, TGT=target, ARGS=args, WD=ROOT, ICO=ICON)
            subprocess.run(["powershell", "-NoProfile", "-Command", ps], env=env, creationflags=NO_WINDOW)
        else:
            try:
                os.remove(lnk)
            except OSError:
                pass
        return self._autostart_on()

    # ---------- обновления ----------
    def do_update(self):
        if self._busy() or self._job_thread and self._job_thread.is_alive():
            self._js("toast", "Дождись, пока ролики доделаются, потом обнови", "warn")
            self._js("onUpdateFailed")  # кнопка снова нажимается
            return False

        def work():
            import updater
            try:
                updater.apply(self._cfg)
                self._js("onUpdated")
            except Exception as e:
                self._js("toast", "Не получилось обновить: " + str(e), "error")
                self._js("onUpdateFailed")
        threading.Thread(target=work, daemon=True).start()
        return True

    def restart(self):
        import updater
        updater.restart()

    def _after_start(self):
        time.sleep(1.5)
        try:
            from webview.dom import DOMEventHandler

            def on_drop(e):
                files = [f.get("pywebviewFullPath") for f in (e.get("dataTransfer") or {}).get("files", [])]
                self.add_bgs([f for f in files if f])
            self._window.dom.document.events.dragover += DOMEventHandler(lambda e: None, True, True)
            self._window.dom.document.events.drop += DOMEventHandler(on_drop, True, True)
        except Exception as e:
            log(f"Перетаскивание файлов недоступно ({e}) — добавляй фоны кнопкой")
        threading.Thread(target=self._tidy, daemon=True).start()
        threading.Thread(target=self._prep_loop, daemon=True).start()
        self._drop_twitch_login()
        self._background_loops()

    def _drop_twitch_login(self):
        """В 3.23.0 был вход в Twitch, его убрали — стираем сохранённый вход, если он остался."""
        base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
        for p in (os.path.join(base, "StreamClipper", "twitch_login.dat"), os.path.join(APP_DIR, "tw_login.py")):
            try:
                os.remove(p)
            except OSError:
                pass

    def _tidy(self):
        """Порядок в папке: служебное прячем; старое окружение .venv удаляем, если программа уже на своём Python."""
        from util import tidy_root
        tidy_root()
        venv = os.path.join(ROOT, ".venv")
        own = os.path.normcase(os.path.abspath(os.path.join(ROOT, "python")))
        if os.path.isdir(venv) and os.path.normcase(os.path.abspath(sys.executable)).startswith(own):
            try:
                shutil.rmtree(venv)
                log("Удалил старую папку .venv — программа работает на своём Python, освободилось место")
            except OSError:
                pass  # что-то держит файл — попробуем при следующем запуске

    # ---------- фоновые проверки ----------
    def _background_loops(self):
        import updater
        if os.name == "nt":
            exe = os.path.join(ROOT, "StreamClipper.exe")
            if not updater._is_csharp_exe(exe):
                updater.rebuild_exe()  # новый exe с логотипом вместо старого
            updater.refresh_icons()
        try:
            new = updater.check(self._cfg)
            if new:
                self._js("onUpdate", new)
        except Exception:
            pass
        import source as src_mod
        try:
            import tgbot
            threading.Thread(target=tgbot.loop, args=(self,), daemon=True).start()
        except Exception as e:
            log(f"Telegram-команды не запустились: {e}")
        last_upd = time.time()
        while True:
            try:  # одна ошибка (нет сети, занят файл) не должна навсегда выключить слежку
                last_upd = self._look_around(src_mod, updater, last_upd)
            except Exception as e:
                log(f"Фоновая проверка: {str(e)[:150]}")
            time.sleep(120)

    def _look_around(self, src_mod, updater, last_upd):
        if time.time() - last_upd > 15 * 60:  # программа может быть открыта сутками — проверяем обновления сами
            last_upd = time.time()
            try:
                new = updater.check(self._cfg)
                if new:
                    self._js("onUpdate", new)
            except Exception:
                pass
        self._cfg = load_config()
        chans = self._channels()
        status = {}
        for ch in chans:
            try:
                status[ch] = bool(src_mod.is_live(ch))
            except Exception as e:
                status[ch] = None
                if ch not in self._live_err:
                    self._live_err.add(ch)
                    log(f"Не понял, идёт ли стрим у {ch} ({str(e)[:120]}) — проверю позже")
            else:
                self._live_err.discard(ch)
        self._chan_status = status
        self._live = status.get(chans[0]) if chans else None
        self._js("onChannels", status)
        busy = self._running
        every = 60 * int(self._cfg.get("watch_interval_minutes", 20))
        if self._cfg.get("watch_enabled") and not busy and time.time() - self._lwc > every:
            self._lwc = time.time()
            import main
            for ch in self._watched():
                if status.get(ch) is not False:
                    continue  # стрим ещё идёт или Twitch не ответил: незаконченную запись не режем
                try:
                    url = src_mod.latest_vod_url(ch)
                    vid = src_mod.vod_id_from(url) if url else None
                    if url in self._skip_urls or time.time() - self._bad_vods.get(url, 0) < 3 * 3600:
                        continue
                    if vid and vid not in main._state() and not self._running:
                        log(f"Новый стрим у {ch}: {url}")
                        self.start(url, ch)
                        break  # по одному стриму за раз, остальные — на следующей проверке
                except Exception as e:
                    log(f"Проверка канала {ch}: {e}")
        return last_upd

    # ---------- для команд бота и окна ----------
    def _channels(self):
        chans = [c.strip().lower() for c in (self._cfg.get("channels") or []) if str(c).strip()]
        main_ch = (self._cfg.get("channel") or "").strip().lower()
        if main_ch and main_ch not in chans:
            chans.insert(0, main_ch)
        return chans

    def channel_status(self):
        return dict(getattr(self, "_chan_status", {}) or {ch: None for ch in self._channels()})

    def busy(self):
        return self._running

    def status_text(self):
        if not self.busy():
            return "😴 Сейчас ничего не режется. Отправь /cut, чтобы нарезать последний стрим."
        f, st, t = getattr(self, "_progress", (0, "", ""))
        eta = ""
        if 0.03 < f < 1 and getattr(self, "_started_at", None):
            left = (time.time() - self._started_at) * (1 - f) / f
            eta = f", осталось ≈ {max(1, int(left // 60))} мин"
        q = [x["name"] for x in self._queue]
        job = self._cur_job or {}
        return f"⏳ {job.get('who') or job.get('name') or ''}: {t or 'Работаю'} — {int(f * 100)}%{eta}" + (f"\nВ очереди: {', '.join(q)}" if q else "")


def _windows_taskbar_identity():
    """Чтобы на панели задач была иконка StreamClipper, а не Python."""
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("StreamClipper.App")
        except Exception:
            pass


def _file_logging():
    """Всё, что происходит, пишется в temp/app.log — чтобы можно было понять, что случилось."""
    import faulthandler
    import logging
    os.makedirs(WORK, exist_ok=True)
    path = os.path.join(WORK, "app.log")
    try:
        if os.path.getsize(path) > 2_000_000:
            os.replace(path, path + ".old")
    except OSError:
        pass
    f = open(path, "a", encoding="utf-8", buffering=1)
    f.write(f"\n===== запуск {time.strftime('%Y-%m-%d %H:%M:%S')} · версия {app_version()} =====\n")
    add_log_hook(lambda line: f.write(line + "\n"))
    logging.basicConfig(stream=f, level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    native = os.path.join(WORK, "crash_native.txt")
    try:  # прошлый раз программа упала внутри библиотеки — переносим запись в лог, иначе она сотрётся
        with open(native, encoding="utf-8", errors="replace") as c:
            old = c.read(6000).strip()
        if old:
            f.write("!!! прошлый раз программа закрылась из-за сбоя внутри библиотеки:\n" + old + "\n")
    except OSError:
        pass
    faulthandler.enable(open(native, "w"))
    return f


def _job_watchdog(api):
    """Если нарезка 3 минуты не пишет ничего нового — показать, на каком шаге она сейчас (и сохранить в temp/hang.txt)."""
    import traceback as tb
    last_seen = {"n": 0, "t": time.time(), "dumped": False}
    while True:
        time.sleep(5)
        th = api._job_thread
        busy = th is not None and th.is_alive()
        n = len(_LOG_COUNT)
        if not busy or n != last_seen["n"]:
            last_seen.update(n=n, t=time.time(), dumped=False)
            continue
        idle = time.time() - last_seen["t"]
        if idle > STUCK_SEC and not last_seen["dumped"]:
            last_seen["dumped"] = True
            frame = sys._current_frames().get(th.ident)
            if frame is None:
                continue
            stack = tb.extract_stack(frame)
            ours = [f for f in stack if os.path.dirname(os.path.abspath(f.filename)) == APP_DIR]
            where = " → ".join(f"{os.path.basename(f.filename)}:{f.name}" for f in ours[-4:]) or "внутри библиотеки"
            lib = os.path.basename(stack[-1].filename) if stack else "?"
            with open(os.path.join(WORK, "hang.txt"), "w", encoding="utf-8") as h:
                h.write(f"Нарезка {int(idle)} сек без новостей. Версия {app_version()}\n\n" + "".join(tb.format_list(stack)))
                h.write("\nСейчас запущено:\n" + "".join(f"  {c}\n" for c in list(RUNNING.values())))
                h.write("\nВсе потоки:\n")
                for t in threading.enumerate():
                    fr = sys._current_frames().get(t.ident)
                    if fr is not None and t is not th:
                        h.write(f"--- {t.name}\n" + "".join(tb.format_list(tb.extract_stack(fr)[-6:])))
            log(f"⏳ Нарезка уже {int(idle // 60)} мин на одном шаге: {where} (сейчас в {lib}). "
                "Если так и не сдвинется — пришли создателю программы файл temp\\hang.txt")


_LOG_COUNT = []
STUCK_SEC = 180


def _watchdog(api, logf):
    """Если окно перестало обращаться к программе — записать, где что застряло (temp/hang.txt)."""
    import faulthandler
    dumped = False
    start = time.time()
    while True:
        time.sleep(5)
        last = api._last_poll or start
        if time.time() - last > 25 and not dumped:
            dumped = True
            with open(os.path.join(WORK, "hang.txt"), "w", encoding="utf-8") as h:
                h.write(f"Окно не отвечает {int(time.time() - last)} сек. Версия {app_version()}\n\n")
                h.flush()
                faulthandler.dump_traceback(file=h, all_threads=True)
            logf.write("!!! окно не отвечает — состояние записано в temp/hang.txt\n")
        elif time.time() - last < 10:
            dumped = False


def main():
    ensure_dirs()
    logf = _file_logging()
    _windows_taskbar_identity()
    try:
        import webview
    except Exception:
        log("pywebview не установлен — открываю классическое окно")
        import gui_classic
        return gui_classic.main()

    api = Api()
    window = webview.create_window(f"StreamClipper {app_version()}", url=UI, js_api=api, width=1200, height=800,
                                   min_size=(1000, 680), background_color="#111113",
                                   minimized="--minimized" in sys.argv,
                                   maximized="--minimized" not in sys.argv)
    api._window = window
    add_log_hook(lambda line: api._js("onLog", line))
    add_progress_hook(lambda f, st, t: api._js("onProgress", f, st, t))
    add_progress_hook(lambda f, st, t: setattr(api, "_progress", (f, st, t)) if st != "clip" else None)
    threading.Thread(target=_watchdog, args=(api, logf), daemon=True).start()
    threading.Thread(target=_job_watchdog, args=(api,), daemon=True).start()
    add_log_hook(lambda line: _LOG_COUNT.append(1) if len(_LOG_COUNT) < 10**6 else None)
    add_progress_hook(lambda f, st, t: _LOG_COUNT.append(1) if len(_LOG_COUNT) < 10**6 else None)
    log(f"Окно запускается (pywebview {getattr(webview, '__version__', '?')})")
    # окно не должно показывать старый интерфейс из кэша после обновления
    store = os.path.join(WORK, "webview")
    shutil.rmtree(store, ignore_errors=True)
    kw = dict(icon=ICON if os.path.exists(ICON) else None, private_mode=True)
    try:
        webview.start(**kw)
    except TypeError:
        webview.start()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        err = traceback.format_exc()
        os.makedirs(WORK, exist_ok=True)
        with open(os.path.join(WORK, "crash.txt"), "w", encoding="utf-8") as f:
            f.write(err)
        try:
            import gui_classic
            gui_classic.main()
        except Exception:
            pass
