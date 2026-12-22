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

from util import (APP_DIR, BACKGROUNDS, CANCEL, NO_WINDOW, OUTPUT, ROOT, WORK, Cancelled,  # noqa: E402
                  add_log_hook, add_progress_hook, app_version, ensure_dirs, ffmpeg_bin, load_config,
                  log, probe_duration, remove_config_keys, save_config)

VIDEO_EXT = (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v")
THUMBS = os.path.join(WORK, "thumbs")
UI = os.path.join(APP_DIR, "ui", "index.html")
ICON = os.path.join(APP_DIR, "icon.ico")

SETTING_KEYS = ["channel", "clips_per_stream", "min_clip_seconds", "max_clip_seconds", "end_padding_seconds",
                "chat_delay_seconds", "top_height", "top_zoom", "subtitle_size", "subtitle_uppercase",
                "subtitle_position", "anthropic_api_key", "watch_interval_minutes", "mute_swears",
                "notify_windows", "use_viewer_clips", "project_keep_days", "target_mb", "cut_pauses", "max_pause",
                "speaker_switch", "speaker_speed", "subtitle_quality", "subtitle_dictionary", "hook_enabled",
                "chat_overlay", "parts_enabled", "channels", "telegram_commands",
                "yt_minutes", "subtitle_words", "subtitle_color", "subtitle_highlight", "subtitle_offset", "subtitle_outline",
                "chat_size", "chat_pos", "chat_rows", "chat_seconds", "chat_bg", "chat_max",
                "smooth", "glow", "clarity", "zoom_moments"]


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


def _yt_bot(msg):
    m = str(msg).lower()
    return "not a bot" in m or "sign in to confirm" in m or "cookies" in m and "youtube" in m


def _yt_extract(url, base):
    """Данные о видео. Если YouTube просит «подтвердить, что не бот» — пробуем другие клиенты YouTube
    и вход из браузеров на этом компьютере (Firefox, Chrome, Edge…). Возвращает (info, рабочие_настройки)."""
    import yt_dlp
    tries = [base,
             dict(base, extractor_args={"youtube": {"player_client": ["tv", "web_safari", "mweb"]}})]
    for br in ("firefox", "chrome", "edge", "brave", "opera", "vivaldi", "chromium"):
        tries.append(dict(base, cookiesfrombrowser=(br,)))
    first = None
    for i, opts in enumerate(tries):
        try:
            with yt_dlp.YoutubeDL(dict(opts, logger=_QuietLog())) as y:
                info = y.extract_info(url, download=False)
            if i:
                log(f"YouTube: получилось со способом {i + 1}")
            return info, opts
        except Exception as e:  # noqa
            first = first or e
            if not _yt_bot(str(e)):  # другая ошибка (нет видео, нет сети) — дальше пробовать нет смысла
                if i == 0:
                    raise
    raise first


class _QuietLog:
    def debug(self, m): pass
    def info(self, m): pass
    def warning(self, m): pass
    def error(self, m): pass


_YT_UPD = {"done": False}


def _yt_update_soon(force=False):
    """Обновить yt-dlp в фоне: YouTube часто меняется, свежий загрузчик реже упирается в «вы не бот»."""
    if _YT_UPD["done"]:
        return
    mark = os.path.join(WORK, "yt_dlp_updated.txt")
    try:
        if not force and os.path.exists(mark) and time.time() - os.path.getmtime(mark) < 3 * 86400:
            return
    except OSError:
        pass
    _YT_UPD["done"] = True

    def go():
        try:
            py = sys.executable.replace("pythonw.exe", "python.exe")
            r = subprocess.run([py, "-m", "pip", "install", "-q", "-U", "--no-cache-dir", "yt-dlp"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW,
                               timeout=600)
            if r.returncode == 0:
                os.makedirs(WORK, exist_ok=True)
                open(mark, "w").close()
        except Exception:
            pass
    threading.Thread(target=go, daemon=True).start()


class Api:
    """Методы, которые вызывает интерфейс (window.pywebview.api.*)."""

    def __init__(self):
        self._window = None
        _yt_update_soon()  # раз в 3 дня тихо обновляем загрузчик YouTube
        self._job_thread = None
        self._prep = {"proc": None, "frac": 0.0, "paused": False, "speed": None, "fails": 0, "wake": threading.Event()}
        self._cfg = load_config()
        self._lwc = 0
        self._skip_urls = set()
        self._tw_proc = None
        self._bad_vods = {}  # записи, которые Twitch не отдаёт: слежка вернётся к ним через 3 часа
        self._discard = False
        self._cur_url = None
        self._live = None
        self._events = []
        self._qlock = threading.Lock()
        self._last_poll = 0
        self._started = False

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
        self._last_poll = time.time()
        if not self._started:
            self._started = True
            threading.Thread(target=self._after_start, daemon=True).start()
        return {
            "version": app_version(),
            "channel": self._cfg["channel"],
            "watch": bool(self._cfg.get("watch_enabled")),
            "autostart": self._autostart_on(),
            "settings": {k: self._cfg.get(k) for k in SETTING_KEYS},
            "background": "folder",
            "balls": [{"id": k, "name": v[1], "on": k in (self._cfg.get("balls") or [])}
                      for k, v in __import__("balls").SCENES.items()],
            "animations": self._cfg.get("animations", []),
            "busy": bool(self._job_thread and self._job_thread.is_alive()),
            "live": self._live,
            "telegram": self._tg_state(),
            "twitch_login": self.twitch_login_state(),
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
        open_path({"out": OUTPUT, "bg": BACKGROUNDS}.get(which, ROOT))

    # ---------- нарезка ----------
    def start(self, url=None):
        if self._job_thread and self._job_thread.is_alive():
            return False
        CANCEL.clear()
        self._cfg = load_config()
        self._started_at = time.time()
        self._progress = (0, "audio", "Запускаю")
        self._job_thread = threading.Thread(target=self._job, args=((url or "").strip() or None,), daemon=True)
        self._job_thread.start()
        return True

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

    def _job(self, url):
        log("Начинаю: загружаю модули нарезки…")
        self._job_beat = time.time()
        import main
        import source as src_mod
        log("Модули загружены")
        cfg = dict(self._cfg)
        cfg["open_folder_when_done"] = False
        ok = False
        try:
            if url and os.path.isfile(url):
                s = src_mod.LocalSource(url, None, cfg, WORK)
                s.work = os.path.join(WORK, s.name())
                os.makedirs(s.work, exist_ok=True)
                ok = bool(main.process(s, cfg))
            else:
                if not url and not self._channels():
                    log("Сначала впиши ник стримера: Настройки → «Канал и ролики».")
                    return
                if not url:
                    log("Ищу последний стрим…")
                    url = src_mod.latest_vod_url((self._channels() or [cfg["channel"]])[0])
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
            if e.need_login:
                self._js("onNeedLogin", url)
        except Exception as e:
            log("Ошибка: " + str(e))
            log(traceback.format_exc()[-1500:])
            log("Нажми «Сообщить о проблеме» слева внизу: лог приложится сам.")
        finally:
            self._cur_url = None
            self._discard = False
            self._js("onDone", ok, CANCEL.is_set())

    def set_watch(self, on):
        self._cfg["watch_enabled"] = bool(on)
        save_config({"watch_enabled": bool(on)})
        self._lwc = 0
        log("Слежка за стримами " + ("включена" if on else "выключена"))
        return True

    # ---------- ролики ----------
    def _stream_dirs(self):
        """Папки со стримами: новые — готовые_ролики/<ник>/<номер>, старые — готовые_ролики/<имя>."""
        out = []
        for d in glob.glob(os.path.join(OUTPUT, "*")):
            if not os.path.isdir(d):
                continue
            if glob.glob(os.path.join(d, "*.mp4")):
                out.append((None, d))
            for sub in glob.glob(os.path.join(d, "*")):
                if os.path.isdir(sub) and not os.path.basename(sub).startswith(".") and glob.glob(os.path.join(sub, "*.mp4")):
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

    def recent(self, n=8):
        clips = []
        for _, d in self._stream_dirs()[:6]:
            clips += [f for f in glob.glob(os.path.join(d, "*.mp4")) if ".tmp" not in os.path.basename(f)]
        clips.sort(key=os.path.getmtime, reverse=True)
        return [self._clip(p) for p in clips[:n]]

    def _clip(self, p):
        name = os.path.splitext(os.path.basename(p))[0]
        proj = os.path.join(os.path.dirname(p), ".projects", name, "project.json")
        return {"path": p, "name": name, "dur": duration(p), "thumb": thumb_data(p, 240),
                "editable": os.path.exists(proj), "mb": round(os.path.getsize(p) / 1048576, 1)}

    def list_clips(self):
        out = []
        for channel, d in self._stream_dirs()[:30]:
            files = [f for f in glob.glob(os.path.join(d, "*.mp4")) if ".tmp" not in os.path.basename(f)]
            files.sort(key=lambda p: (int(os.path.splitext(os.path.basename(p))[0])
                                      if os.path.splitext(os.path.basename(p))[0].isdigit() else 10**6, p))
            out.append({
                "name": f"{channel} · стрим {os.path.basename(d)}" if channel else os.path.basename(d),
                "path": d,
                "date": time.strftime("%d.%m.%Y, %H:%M", time.localtime(os.path.getmtime(d))),
                "clips": [self._clip(p) for p in files],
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
        return {
            "clip": clip, "name": proj.get("name"), "src_len": round(src_len, 2), "offset": off,
            "start": round(proj["start"] - off, 2), "end": round(proj["end"] - off, 2),
            "cuts": [[round(a - off, 2), round(b - off, 2)] for a, b in proj.get("cuts") or []],
            "hook": [round(proj["hook"][0] - off, 2), round(proj["hook"][1] - off, 2)] if proj.get("hook") else None,
            "part": proj.get("part"),
            "chat": [{"i": i, "t": round(c[0] - off, 2), "nick": str(c[1])[:16], "msg": str(c[2])[:60],
                      "off": i in set(proj.get("chat_off") or [])} for i, c in enumerate(proj.get("chat") or [])],
            "chat_on": proj.get("chat_on") if proj.get("chat_on") is not None else bool(self._cfg.get("chat_overlay", True)),
            "words": words, "bg_note": bg.get("note", ""), "bg_path": bg.get("path", ""),
            "src_url": media.url(src), "clip_url": media.url(clip, int(os.path.getmtime(clip))),
            "strip": strip, "wave": wave, "bgs": self._bg_choices(),
            "telegram": __import__("notify").ready(self._cfg),
            "range": self._fmt_range(off, proj.get("source_end", off + src_len)),
        }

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

    def _bg_choices(self):
        out = [{"id": "keep", "label": "Как сейчас", "kind": "keep"}, {"id": "random", "label": "Случайный", "kind": "random"}]
        for k, v in __import__("balls").SCENES.items():
            out.append({"id": "balls:" + k, "label": v[1], "kind": "balls", "thumb": f"balls/{k}.jpg"})
        for f in self._bg_files()[:24]:
            out.append({"id": "file:" + f, "label": os.path.splitext(os.path.basename(f))[0], "kind": "file",
                        "thumb": thumb_data(f, 200, 3)})
        return out

    def editor_pauses(self, clip, start, end):
        """Кнопка «Убрать паузы» в редакторе: вырезы пауз для текущих границ (время от начала исходника)."""
        import pauses
        d = self._proj_dir(clip)
        with open(os.path.join(d, "project.json"), encoding="utf-8") as f:
            proj = json.load(f)
        off = proj["source_offset"]
        cfg = load_config()
        cuts = pauses.find_cuts(os.path.join(d, proj.get("source", "source.mp4")), off, proj.get("words"),
                                off + float(start), off + float(end), float(cfg.get("max_pause", 0.5)))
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
            cfg = load_config()
            render.render_project(d, cfg, clip)
            import media
            self._js("onEditorDone", True, media.url(clip, int(time.time())))
        except Exception as e:
            log("Редактор: " + str(e))
            log(traceback.format_exc()[-1200:])
            self._js("onEditorDone", False, str(e))

    def telegram_send(self, clip):
        def work():
            import notify
            try:
                notify.send_file_now(load_config(), clip)
                self._js("toast", "Отправил в Telegram", "ok")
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

    # вход в Twitch (записи, которые без входа не отдаются); сам пропуск в окно программы и в лог не попадает
    def twitch_login_state(self):
        import tw_login
        return {"login": (tw_login.load() or {}).get("login"), "opened": bool(self._tw_proc and self._tw_proc.poll() is None)}

    def twitch_login(self):
        if self._tw_proc and self._tw_proc.poll() is None:
            return False  # окно входа уже открыто
        self._tw_proc = pr = subprocess.Popen([sys.executable, os.path.join(APP_DIR, "tw_login.py")], stdin=subprocess.DEVNULL,
                                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)

        def wait():
            code = pr.wait()
            if code == 0:
                self._bad_vods.clear()
                log("Вход в Twitch выполнен.")
            elif code != 2:
                log(f"Окно входа в Twitch не сработало (код {code}). Пришли эту строку создателю программы.")
            self._js("onTwitchLogin", self.twitch_login_state(), code)
        threading.Thread(target=wait, daemon=True).start()
        return True

    def twitch_logout(self):
        import tw_login
        tw_login.forget()
        return self.twitch_login_state()

    def twitch_keys(self, cid, secret):
        import twitch_api
        res = twitch_api.check(cid.strip(), secret.strip(), self._cfg.get("channel", ""))
        if res.get("ok"):
            save_config({"twitch_client_id": cid.strip(), "twitch_client_secret": secret.strip()})
            self._cfg = load_config()
        return res

    # ---------- фоны ----------
    def _bg_files(self):
        out = []
        for e in VIDEO_EXT:
            out += glob.glob(os.path.join(BACKGROUNDS, "**", "*" + e), recursive=True)
            out += glob.glob(os.path.join(BACKGROUNDS, "**", "*" + e.upper()), recursive=True)
        return sorted(set(out), key=lambda p: os.path.basename(p).lower())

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

        def work():
            n = 0
            for f in files:
                dst = os.path.join(BACKGROUNDS, os.path.basename(f))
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
                base = {"quiet": True, "no_warnings": True, "noprogress": True, "socket_timeout": 30,
                        "noplaylist": True, "retries": 5}
                info, base = _yt_extract(url, base)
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
                out = os.path.join(BACKGROUNDS, name + ".mp4")
                k = 2
                while os.path.exists(out):
                    out = os.path.join(BACKGROUNDS, f"{name} ({k}).mp4")
                    k += 1
                os.makedirs(BACKGROUNDS, exist_ok=True)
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
                elif _yt_bot(msg):
                    _yt_update_soon(force=True)
                    msg = ("YouTube решил, что это бот, и не отдаёт видео. Что можно сделать:\n"
                           "• выключи VPN/прокси и попробуй ещё раз;\n"
                           "• зайди на youtube.com в браузере Firefox (или Chrome/Edge, закрыв его) — программа возьмёт оттуда вход;\n"
                           "• перезапусти программу — она уже обновляет загрузчик YouTube;\n"
                           "• или скачай видео сам и перетащи файл в этот блок.")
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
        if os.path.dirname(os.path.abspath(path)).startswith(os.path.abspath(BACKGROUNDS)):
            try:
                os.remove(path)
                return True
            except OSError as e:
                log(f"Не удалил: {e}")
        return False

    # подготовка запаса шариков: по одному видео в отдельном процессе с низким приоритетом
    def prep_state(self):
        import balls
        on = [k for k in balls.SCENES if k in (self._cfg.get("balls") or [])]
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
        return bool(self._job_thread and self._job_thread.is_alive() or e and e.is_alive())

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
                todo = balls.missing([k for k in balls.SCENES if k in (cfg.get("balls") or [])]) if cfg.get("balls_prepare") else []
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
                "balls_left": len(balls.missing([k for k in (self._cfg.get("balls") or []) if k in balls.SCENES])), "own": len(self._bg_files())}

    def set_balls(self, names):
        """Галочки сцен с шариками на вкладке «Фоны»."""
        import balls
        save_config({"balls": [k for k in balls.SCENES if k in (names or [])]})
        self._cfg = load_config()
        self._prep["wake"].set()
        return self.prep_state()

    def bg_options(self, mode, animations):
        save_config({"background": mode, "animations": list(animations)})
        self._cfg = load_config()
        return True

    # ---------- настройки ----------
    def save_settings(self, data):
        new = {}
        ints = {"clips_per_stream", "min_clip_seconds", "max_clip_seconds", "chat_delay_seconds", "top_height",
                "subtitle_size", "watch_interval_minutes", "project_keep_days", "target_mb", "speaker_speed",
                "subtitle_words", "subtitle_offset", "subtitle_outline", "chat_size", "chat_rows", "chat_bg", "chat_max", "glow", "clarity"}
        floats = {"end_padding_seconds", "top_zoom", "max_pause", "chat_seconds"}
        for k in SETTING_KEYS:
            if k not in data:
                continue
            v = data[k]
            try:
                if k in ints:
                    v = int(round(float(v)))
                elif k in floats:
                    v = round(float(v), 2)
                elif k in ("subtitle_uppercase", "mute_swears", "notify_windows", "use_viewer_clips", "cut_pauses",
                           "speaker_switch", "hook_enabled", "chat_overlay", "parts_enabled", "telegram_commands",
                           "zoom_moments"):
                    v = bool(v)
                elif k == "smooth":
                    v = "strong" if v == "strong" else "off"
                elif k in ("subtitle_color", "subtitle_highlight"):
                    v = str(v).strip().lstrip("#").upper()
                    if not __import__("re").fullmatch(r"[0-9A-F]{6}", v):
                        continue
                elif k == "chat_pos":
                    if v not in ("lb", "rb", "lt", "rt"):
                        continue
                elif k == "channel":
                    v = str(v).strip().lower().rstrip("/").split("/")[-1].lstrip("@")
                elif k == "channels":
                    import re as _re
                    raw = v if isinstance(v, list) else _re.split(r"[\s,;]+", str(v))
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
        if not new.get("channel"):
            new.pop("channel", None)
        if new.get("min_clip_seconds", 0) >= new.get("max_clip_seconds", 999):
            new["min_clip_seconds"] = max(5, new["max_clip_seconds"] - 5)
        save_config(new)
        self._cfg = load_config()
        return self.init()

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
        if self._job_thread and self._job_thread.is_alive():
            self._js("toast", "Дождись окончания нарезки, потом обнови", "warn")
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
        self._background_loops()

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
        new = updater.check(self._cfg)
        if new:
            self._js("onUpdate", new)
        import source as src_mod
        try:
            import tgbot
            threading.Thread(target=tgbot.loop, args=(self,), daemon=True).start()
        except Exception as e:
            log(f"Telegram-команды не запустились: {e}")
        last_upd = time.time()
        while True:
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
                except Exception:
                    status[ch] = None
            self._chan_status = status
            self._live = status.get(chans[0]) if chans else None
            self._js("onChannels", status)
            busy = self._job_thread is not None and self._job_thread.is_alive()
            every = 60 * int(self._cfg.get("watch_interval_minutes", 20))
            if self._cfg.get("watch_enabled") and not busy and time.time() - self._lwc > every:
                self._lwc = time.time()
                import main
                for ch in chans:
                    if status.get(ch):
                        continue  # стрим ещё идёт
                    try:
                        url = src_mod.latest_vod_url(ch)
                        vid = src_mod.vod_id_from(url) if url else None
                        if url in self._skip_urls or time.time() - self._bad_vods.get(url, 0) < 3 * 3600:
                            continue
                        if vid and vid not in main._state():
                            log(f"Новый стрим у {ch}: {url}")
                            self.start(url)
                            break  # по одному стриму за раз, остальные — на следующей проверке
                    except Exception as e:
                        log(f"Проверка канала {ch}: {e}")
            time.sleep(120)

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
        return self._job_thread is not None and self._job_thread.is_alive()

    def status_text(self):
        if not self.busy():
            return "😴 Сейчас ничего не режется. Отправь /cut, чтобы нарезать последний стрим."
        f, st, t = getattr(self, "_progress", (0, "", ""))
        eta = ""
        if 0.03 < f < 1 and getattr(self, "_started_at", None):
            left = (time.time() - self._started_at) * (1 - f) / f
            eta = f", осталось ≈ {max(1, int(left // 60))} мин"
        return f"⏳ {t or 'Работаю'} — {int(f * 100)}%{eta}"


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
    faulthandler.enable(open(os.path.join(WORK, "crash_native.txt"), "w"))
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
