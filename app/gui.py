"""StreamClipper — окно программы (интерфейс на HTML в стиле Muse, движок pywebview)."""
import base64
import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from util import (APP_DIR, BACKGROUNDS, CANCEL, NO_WINDOW, OUTPUT, ROOT, WORK, Cancelled,  # noqa: E402
                  add_log_hook, add_progress_hook, app_version, ensure_dirs, ffmpeg_bin, load_config,
                  log, probe_duration, save_config)

VIDEO_EXT = (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v")
THUMBS = os.path.join(WORK, "thumbs")
UI = os.path.join(APP_DIR, "ui", "index.html")
ICON = os.path.join(APP_DIR, "icon.ico")

SETTING_KEYS = ["channel", "clips_per_stream", "min_clip_seconds", "max_clip_seconds", "end_padding_seconds",
                "chat_delay_seconds", "top_height", "top_zoom", "subtitle_size", "subtitle_uppercase",
                "subtitle_position", "anthropic_api_key", "watch_interval_minutes"]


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
        self.window = None
        self.job = None
        self.cfg = load_config()
        self.last_watch_check = 0
        self.live = None
        self._events = []
        self._qlock = threading.Lock()
        self.last_poll = 0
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
        self.last_poll = time.time()
        with self._qlock:
            ev, self._events = self._events, []
        return ev

    # ---------- общее ----------
    def init(self):
        self.cfg = load_config()
        self.last_poll = time.time()
        if not self._started:
            self._started = True
            threading.Thread(target=self._after_start, daemon=True).start()
        return {
            "version": app_version(),
            "channel": self.cfg["channel"],
            "watch": bool(self.cfg.get("watch_enabled")),
            "autostart": self._autostart_on(),
            "settings": {k: self.cfg.get(k) for k in SETTING_KEYS},
            "background": self.cfg.get("background", "mix"),
            "animations": self.cfg.get("animations", []),
            "busy": bool(self.job and self.job.is_alive()),
            "live": self.live,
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
        if self.job and self.job.is_alive():
            return False
        CANCEL.clear()
        self.cfg = load_config()
        self.job = threading.Thread(target=self._job, args=((url or "").strip() or None,), daemon=True)
        self.job.start()
        return True

    def cancel(self):
        CANCEL.set()
        return True

    def _job(self, url):
        import main
        import source as src_mod
        cfg = dict(self.cfg)
        cfg["open_folder_when_done"] = False
        ok = False
        try:
            if url and os.path.isfile(url):
                s = src_mod.LocalSource(url, None, cfg, WORK)
                s.work = os.path.join(WORK, s.name())
                os.makedirs(s.work, exist_ok=True)
                ok = bool(main.process(s, cfg))
            else:
                if not url:
                    log("Ищу последний стрим…")
                    url = src_mod.latest_vod_url(cfg["channel"])
                    if not url:
                        log("У канала нет записей стримов (скрыты или удалены).")
                        return
                ok = bool(main.run_twitch(url, cfg))
        except Cancelled:
            log("Остановлено.")
        except Exception as e:
            log("Ошибка: " + str(e))
            log(traceback.format_exc()[-1500:])
            log("Скопируй текст ошибки и пришли Claude.")
        finally:
            self._js("onDone", ok, CANCEL.is_set())

    def set_watch(self, on):
        self.cfg["watch_enabled"] = bool(on)
        save_config({"watch_enabled": bool(on)})
        self.last_watch_check = 0
        log("Слежка за стримами " + ("включена" if on else "выключена"))
        return True

    # ---------- ролики ----------
    def recent(self, n=8):
        clips = glob.glob(os.path.join(OUTPUT, "*", "*.mp4"))
        clips.sort(key=os.path.getmtime, reverse=True)
        return [self._clip(p) for p in clips[:n]]

    def _clip(self, p):
        return {"path": p, "name": os.path.splitext(os.path.basename(p))[0], "dur": duration(p),
                "thumb": thumb_data(p, 240)}

    def list_clips(self):
        dirs = [d for d in glob.glob(os.path.join(OUTPUT, "*")) if os.path.isdir(d)]
        dirs.sort(key=os.path.getmtime, reverse=True)
        out = []
        for d in dirs[:20]:
            z = d + ".zip"
            out.append({
                "name": os.path.basename(d), "path": d, "zip": z if os.path.exists(z) else None,
                "date": time.strftime("%d.%m.%Y, %H:%M", time.localtime(os.path.getmtime(d))),
                "clips": [self._clip(p) for p in sorted(glob.glob(os.path.join(d, "*.mp4")))],
            })
        return out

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
            files = self.window.create_file_dialog(kind, allow_multiple=True, file_types=ft)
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

    def delete_bg(self, path):
        if os.path.dirname(os.path.abspath(path)).startswith(os.path.abspath(BACKGROUNDS)):
            try:
                os.remove(path)
                return True
            except OSError as e:
                log(f"Не удалил: {e}")
        return False

    def bg_options(self, mode, animations):
        save_config({"background": mode, "animations": list(animations)})
        self.cfg = load_config()
        return True

    # ---------- настройки ----------
    def save_settings(self, data):
        new = {}
        ints = {"clips_per_stream", "min_clip_seconds", "max_clip_seconds", "chat_delay_seconds", "top_height",
                "subtitle_size", "watch_interval_minutes"}
        floats = {"end_padding_seconds", "top_zoom"}
        for k in SETTING_KEYS:
            if k not in data:
                continue
            v = data[k]
            try:
                if k in ints:
                    v = int(round(float(v)))
                elif k in floats:
                    v = round(float(v), 2)
                elif k == "subtitle_uppercase":
                    v = bool(v)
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
        self.cfg = load_config()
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
        if self.job and self.job.is_alive():
            self._js("toast", "Дождись окончания нарезки, потом обнови", "warn")
            return False

        def work():
            import updater
            try:
                updater.apply(self.cfg)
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
            self.window.dom.document.events.dragover += DOMEventHandler(lambda e: None, True, True)
            self.window.dom.document.events.drop += DOMEventHandler(on_drop, True, True)
        except Exception as e:
            log(f"Перетаскивание файлов недоступно ({e}) — добавляй фоны кнопкой")
        self.background_loops()

    # ---------- фоновые проверки ----------
    def background_loops(self):
        import updater
        if os.name == "nt":
            exe = os.path.join(ROOT, "StreamClipper.exe")
            if not updater._is_csharp_exe(exe):
                updater.rebuild_exe()  # новый exe с логотипом вместо старого
        new = updater.check(self.cfg)
        if new:
            self._js("onUpdate", new)
        import source as src_mod
        while True:
            ch = self.cfg.get("channel", "")
            try:
                live = src_mod.is_live(ch)
                self.live = live
                self._js("onStatus", live)
                busy = self.job and self.job.is_alive()
                every = 60 * int(self.cfg.get("watch_interval_minutes", 20))
                if self.cfg.get("watch_enabled") and not live and not busy \
                        and time.time() - self.last_watch_check > every:
                    self.last_watch_check = time.time()
                    import main
                    url = src_mod.latest_vod_url(ch)
                    vid = src_mod.vod_id_from(url) if url else None
                    if vid and vid not in main._state():
                        log(f"Нашёл новый стрим: {url}")
                        self._js("onAutoStart", url)
            except Exception as e:
                self._js("onStatus", None)
                log(f"Проверка канала: {e}")
            time.sleep(120)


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


def _watchdog(api, logf):
    """Если окно перестало обращаться к программе — записать, где что застряло (temp/hang.txt)."""
    import faulthandler
    dumped = False
    start = time.time()
    while True:
        time.sleep(5)
        last = api.last_poll or start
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
                                   minimized="--minimized" in sys.argv)
    api.window = window
    add_log_hook(lambda line: api._js("onLog", line))
    add_progress_hook(lambda f, st, t: api._js("onProgress", f, st, t))
    threading.Thread(target=_watchdog, args=(api, logf), daemon=True).start()
    log(f"Окно запускается (pywebview {getattr(webview, '__version__', '?')})")
    kw = dict(icon=ICON if os.path.exists(ICON) else None, private_mode=False,
              storage_path=os.path.join(WORK, "webview"))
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
