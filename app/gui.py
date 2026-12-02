"""StreamClipper — окно программы."""
import glob
import hashlib
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import traceback
from tkinter import filedialog, messagebox

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import customtkinter as ctk  # noqa: E402
from PIL import Image  # noqa: E402

import updater  # noqa: E402
from util import (APP_DIR, BACKGROUNDS, CANCEL, NO_WINDOW, OUTPUT, ROOT, WORK, Cancelled,  # noqa: E402
                  add_log_hook, add_progress_hook, app_version, ensure_dirs, ffmpeg_bin, load_config,
                  log, probe_duration, save_config)

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    HAS_DND = True
except Exception:
    HAS_DND = False

VIDEO_EXT = (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v")
THUMBS = os.path.join(WORK, "thumbs")

ACCENT = "#7F77DD"
ACCENT_HOVER = "#6A62C9"
CARD = ("#FFFFFF", "#2D2D2D")
CARD2 = ("#F3F3F3", "#1F1F1F")
MUTED = ("#6B6B6B", "#9A9A9A")
OK = ("#2F8F4E", "#5DCA8A")

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")


def open_path(p):
    if os.name == "nt":
        os.startfile(p)
    else:
        subprocess.Popen(["xdg-open", p])


def show_in_folder(p):
    if os.name == "nt":
        subprocess.Popen(["explorer", "/select,", os.path.normpath(p)])
    else:
        open_path(os.path.dirname(p))


def thumb(video, width=150, at=1.5):
    """Картинка-превью видео (кэшируется)."""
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
                            "-vf", f"scale={width}:-2", out], creationflags=NO_WINDOW, timeout=30)
        except Exception:
            return None
    return out if os.path.exists(out) else None


def fmt_dur(s):
    s = int(s)
    return f"{s // 60}:{s % 60:02d}"


BaseTk = ctk.CTk


class App(BaseTk):
    def __init__(self):
        super().__init__()
        if HAS_DND:
            try:
                self.TkdndVersion = TkinterDnD._require(self)
            except Exception:
                pass
        ensure_dirs()
        self.cfg = load_config()
        self.q = queue.Queue()
        self.job = None
        self.images = []
        self.last_watch_check = 0
        self.title(f"StreamClipper {app_version()}")
        self.geometry("1100x760")
        self.minsize(960, 640)
        ico = os.path.join(APP_DIR, "icon.ico")
        if os.name == "nt" and os.path.exists(ico):
            try:
                self.iconbitmap(ico)
            except Exception:
                pass
        elif os.path.exists(os.path.join(APP_DIR, "logo.png")):
            try:
                from PIL import ImageTk
                self._icon = ImageTk.PhotoImage(Image.open(os.path.join(APP_DIR, "logo.png")))
                self.iconphoto(True, self._icon)
            except Exception:
                pass

        add_log_hook(lambda line: self.q.put(("log", line)))
        add_progress_hook(lambda f, st, t: self.q.put(("progress", (f, st, t))))

        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self._sidebar()
        self.pages = {
            "cut": self._page_cut(),
            "bg": self._page_bg(),
            "clips": self._page_clips(),
            "settings": self._page_settings(),
        }
        self.show("cut")
        self.after(100, self._poll)
        threading.Thread(target=self._check_update, daemon=True).start()
        threading.Thread(target=self._status_loop, daemon=True).start()
        if "--minimized" in sys.argv:
            self.after(500, self.iconify)

    # ---------------- каркас ----------------
    def _sidebar(self):
        sb = ctk.CTkFrame(self, width=190, corner_radius=0)
        sb.grid(row=0, column=0, sticky="nsw")
        sb.grid_propagate(False)
        logo = None
        lp = os.path.join(APP_DIR, "logo.png")
        if os.path.exists(lp):
            im = Image.open(lp)
            logo = ctk.CTkImage(light_image=im, dark_image=im, size=(32, 32))
            self.images.append(logo)
        ctk.CTkLabel(sb, text="  StreamClipper", image=logo, compound="left",
                     font=ctk.CTkFont(size=18, weight="bold")).pack(anchor="w", padx=14, pady=(18, 16))
        self.nav = {}
        for key, text in (("cut", "▶   Нарезка"), ("bg", "🖼   Фоны"), ("clips", "🎬   Ролики"),
                          ("settings", "⚙   Настройки")):
            b = ctk.CTkButton(sb, text=text, anchor="w", height=38, corner_radius=8, fg_color="transparent",
                              text_color=("gray10", "gray90"), hover_color=("gray80", "gray25"),
                              font=ctk.CTkFont(size=14), command=lambda k=key: self.show(k))
            b.pack(fill="x", padx=10, pady=2)
            self.nav[key] = b
        self.update_box = ctk.CTkFrame(sb, fg_color=("#E6F1FB", "#1B2A3A"), corner_radius=10)
        self.update_lbl = ctk.CTkLabel(self.update_box, text="", wraplength=150, justify="left",
                                       text_color=("#0C447C", "#B5D4F4"))
        self.update_lbl.pack(padx=10, pady=(10, 4), anchor="w")
        self.update_btn = ctk.CTkButton(self.update_box, text="Обновить", height=30, command=self._do_update)
        self.update_btn.pack(padx=10, pady=(0, 10), fill="x")
        ctk.CTkLabel(sb, text=f"версия {app_version()}", text_color=MUTED).pack(side="bottom", pady=10)

    def show(self, key):
        for k, p in self.pages.items():
            p.grid_forget()
            self.nav[k].configure(fg_color="transparent")
        self.pages[key].grid(row=0, column=1, sticky="nsew", padx=18, pady=18)
        self.nav[key].configure(fg_color=("gray78", "gray22"))
        if key == "clips":
            self._refresh_clips()
        if key == "bg":
            self._refresh_bg()

    def card(self, parent, **kw):
        return ctk.CTkFrame(parent, fg_color=CARD, corner_radius=12, **kw)

    # ---------------- Нарезка ----------------
    def _page_cut(self):
        pg = ctk.CTkFrame(self, fg_color="transparent")
        pg.grid_columnconfigure(0, weight=1)

        head = self.card(pg)
        head.grid(row=0, column=0, sticky="ew")
        head.grid_columnconfigure(1, weight=1)
        self.avatar = ctk.CTkLabel(head, text=self.cfg["channel"][:1].upper(), width=46, height=46,
                                   corner_radius=23, fg_color=("#CECBF6", "#3C3489"),
                                   font=ctk.CTkFont(size=18, weight="bold"))
        self.avatar.grid(row=0, column=0, rowspan=2, padx=14, pady=14)
        self.chan_lbl = ctk.CTkLabel(head, text=self.cfg["channel"], font=ctk.CTkFont(size=16, weight="bold"))
        self.chan_lbl.grid(row=0, column=1, sticky="sw")
        self.status_lbl = ctk.CTkLabel(head, text="проверяю статус…", text_color=MUTED)
        self.status_lbl.grid(row=1, column=1, sticky="nw")
        self.watch_var = ctk.BooleanVar(value=bool(self.cfg.get("watch_enabled")))
        ctk.CTkSwitch(head, text="Следить за стримами и резать сам", variable=self.watch_var,
                      command=self._toggle_watch, progress_color=ACCENT).grid(row=0, column=2, rowspan=2, padx=16)

        row = ctk.CTkFrame(pg, fg_color="transparent")
        row.grid(row=1, column=0, sticky="ew", pady=14)
        row.grid_columnconfigure(0, weight=1)
        self.url_entry = ctk.CTkEntry(row, height=42, placeholder_text="Ссылка на стрим (пусто = последний стрим)")
        self.url_entry.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self.go_btn = ctk.CTkButton(row, text="Нарезать", height=42, width=150, fg_color=ACCENT,
                                    hover_color=ACCENT_HOVER, font=ctk.CTkFont(size=15, weight="bold"),
                                    command=self._start_or_cancel)
        self.go_btn.grid(row=0, column=1)

        pc = self.card(pg)
        pc.grid(row=2, column=0, sticky="ew")
        pc.grid_columnconfigure(0, weight=1)
        self.stage_lbl = ctk.CTkLabel(pc, text="Готов к работе", font=ctk.CTkFont(size=14, weight="bold"))
        self.stage_lbl.grid(row=0, column=0, sticky="w", padx=16, pady=(14, 6))
        self.eta_lbl = ctk.CTkLabel(pc, text="", text_color=MUTED)
        self.eta_lbl.grid(row=0, column=1, sticky="e", padx=16, pady=(14, 6))
        self.pbar = ctk.CTkProgressBar(pc, height=10, progress_color=ACCENT)
        self.pbar.set(0)
        self.pbar.grid(row=1, column=0, columnspan=2, sticky="ew", padx=16)
        steps = ctk.CTkFrame(pc, fg_color="transparent")
        steps.grid(row=2, column=0, columnspan=2, sticky="w", padx=12, pady=(8, 4))
        self.step_lbls = {}
        for key, text in (("audio", "Звук"), ("chat", "Чат"), ("moments", "Моменты"),
                          ("transcribe", "Субтитры"), ("render", "Монтаж")):
            l = ctk.CTkLabel(steps, text="○ " + text, text_color=MUTED)
            l.pack(side="left", padx=6)
            self.step_lbls[key] = (l, text)
        self.logbox = ctk.CTkTextbox(pc, height=130, font=ctk.CTkFont(family="Consolas", size=12),
                                     fg_color=CARD2)
        self.logbox.grid(row=3, column=0, columnspan=2, sticky="ew", padx=16, pady=(6, 16))
        self.logbox.configure(state="disabled")

        rh = ctk.CTkFrame(pg, fg_color="transparent")
        rh.grid(row=3, column=0, sticky="ew", pady=(16, 6))
        ctk.CTkLabel(rh, text="Последние ролики", font=ctk.CTkFont(size=15, weight="bold")).pack(side="left")
        ctk.CTkButton(rh, text="Открыть папку", width=120, height=28, fg_color="transparent", border_width=1,
                      command=lambda: open_path(OUTPUT)).pack(side="right")
        self.recent = ctk.CTkFrame(pg, fg_color="transparent")
        self.recent.grid(row=4, column=0, sticky="ew")
        self._fill_recent()
        return pg

    def _clip_tile(self, parent, path, w=120):
        f = ctk.CTkFrame(parent, fg_color=CARD, corner_radius=10)
        t = thumb(path, w * 2)
        if t:
            im = Image.open(t)
            h = int(w * im.height / im.width)
            img = ctk.CTkImage(light_image=im, dark_image=im, size=(w, h))
            self.images.append(img)
            b = ctk.CTkButton(f, image=img, text="", width=w, height=h, fg_color="transparent",
                              hover_color=("gray85", "gray30"), command=lambda: open_path(path))
        else:
            b = ctk.CTkButton(f, text="▶", width=w, height=int(w * 16 / 9), command=lambda: open_path(path))
        b.pack(padx=4, pady=(4, 0))
        try:
            d = fmt_dur(probe_duration(path))
        except Exception:
            d = ""
        ctk.CTkLabel(f, text=f"{os.path.splitext(os.path.basename(path))[0]} · {d}",
                     font=ctk.CTkFont(size=12)).pack(pady=(2, 6))
        return f

    def _all_clips(self):
        clips = glob.glob(os.path.join(OUTPUT, "*", "*.mp4"))
        clips.sort(key=os.path.getmtime, reverse=True)
        return clips

    def _fill_recent(self):
        for w in self.recent.winfo_children():
            w.destroy()
        clips = self._all_clips()[:6]
        if not clips:
            ctk.CTkLabel(self.recent, text="Тут появятся готовые ролики", text_color=MUTED).pack(anchor="w")
            return
        for p in clips:
            self._clip_tile(self.recent, p, 110).pack(side="left", padx=(0, 10))

    def _toggle_watch(self):
        self.cfg["watch_enabled"] = bool(self.watch_var.get())
        save_config({"watch_enabled": self.cfg["watch_enabled"]})
        log("Слежка за стримами " + ("включена" if self.cfg["watch_enabled"] else "выключена"))
        self.last_watch_check = 0

    def _start_or_cancel(self):
        if self.job and self.job.is_alive():
            CANCEL.set()
            self.stage_lbl.configure(text="Останавливаю…")
            return
        self.start_job(self.url_entry.get().strip() or None)

    def start_job(self, url):
        if self.job and self.job.is_alive():
            return
        CANCEL.clear()
        self.cfg = load_config()
        self.pbar.set(0)
        for l, text in self.step_lbls.values():
            l.configure(text="○ " + text, text_color=MUTED)
        self.go_btn.configure(text="Отмена", fg_color=("#A32D2D", "#A32D2D"), hover_color="#791F1F")
        self.started = time.time()
        self.job = threading.Thread(target=self._job, args=(url,), daemon=True)
        self.job.start()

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
            self.q.put(("done", ok))

    # ---------------- Фоны ----------------
    def _page_bg(self):
        pg = ctk.CTkFrame(self, fg_color="transparent")
        pg.grid_columnconfigure(0, weight=1)
        pg.grid_rowconfigure(3, weight=1)

        top = self.card(pg)
        top.grid(row=0, column=0, sticky="ew")
        ctk.CTkLabel(top, text="Что ставить в нижнюю половину", font=ctk.CTkFont(size=14, weight="bold")).grid(
            row=0, column=0, sticky="w", padx=16, pady=(14, 6), columnspan=4)
        modes = {"mix": "Анимации + мои фоны", "generated": "Только анимации", "folder": "Только мои фоны"}
        self.mode_names = modes
        self.mode_seg = ctk.CTkSegmentedButton(top, values=list(modes.values()), command=self._save_bg_opts,
                                               selected_color=ACCENT, selected_hover_color=ACCENT_HOVER)
        self.mode_seg.set(modes.get(self.cfg.get("background", "mix"), modes["mix"]))
        self.mode_seg.grid(row=1, column=0, columnspan=4, sticky="w", padx=16)
        self.anim_vars = {}
        for i, (k, t) in enumerate((("rings", "Шарик в кольцах"), ("strings", "Нитки"),
                                    ("multiply", "Размножение шариков"))):
            v = ctk.BooleanVar(value=k in self.cfg.get("animations", []))
            ctk.CTkCheckBox(top, text=t, variable=v, command=self._save_bg_opts, fg_color=ACCENT).grid(
                row=2, column=i, sticky="w", padx=16, pady=(10, 14))
            self.anim_vars[k] = v

        self.drop = ctk.CTkFrame(pg, height=110, corner_radius=12, border_width=2,
                                 border_color=("gray70", "gray35"), fg_color=CARD2)
        self.drop.grid(row=1, column=0, sticky="ew", pady=14)
        self.drop.grid_propagate(False)
        self.drop.grid_columnconfigure(0, weight=1)
        self.drop.grid_rowconfigure(0, weight=1)
        txt = "⬆  Перетащи сюда ASMR-видео (ковры, мыло, паркур…)\nили нажми, чтобы выбрать файлы" if HAS_DND \
            else "⬆  Нажми, чтобы выбрать ASMR-видео (ковры, мыло, паркур…)"
        self.drop_lbl = ctk.CTkLabel(self.drop, text=txt, text_color=MUTED, font=ctk.CTkFont(size=14))
        self.drop_lbl.grid(row=0, column=0)
        def walk(w):
            yield w
            for ch in w.winfo_children():
                yield from walk(ch)
        for w in walk(self.drop):
            w.bind("<Button-1>", lambda e: self._pick_bg())
            if HAS_DND:
                try:
                    w.drop_target_register(DND_FILES)
                    w.dnd_bind("<<Drop>>", self._on_drop)
                except Exception:
                    pass

        hdr = ctk.CTkFrame(pg, fg_color="transparent")
        hdr.grid(row=2, column=0, sticky="ew")
        self.bg_count = ctk.CTkLabel(hdr, text="", font=ctk.CTkFont(size=15, weight="bold"))
        self.bg_count.pack(side="left")
        ctk.CTkButton(hdr, text="Открыть папку", width=120, height=28, fg_color="transparent", border_width=1,
                      command=lambda: open_path(BACKGROUNDS)).pack(side="right")
        self.bg_list = ctk.CTkScrollableFrame(pg, fg_color="transparent")
        self.bg_list.grid(row=3, column=0, sticky="nsew", pady=(8, 0))
        self.bg_list.grid_columnconfigure((0, 1, 2, 3), weight=1)
        return pg

    def _save_bg_opts(self, *_):
        inv = {v: k for k, v in self.mode_names.items()}
        self.cfg["background"] = inv.get(self.mode_seg.get(), "mix")
        self.cfg["animations"] = [k for k, v in self.anim_vars.items() if v.get()]
        save_config({"background": self.cfg["background"], "animations": self.cfg["animations"]})

    def _pick_bg(self):
        files = filedialog.askopenfilenames(title="Выбери видео для фона",
                                            filetypes=[("Видео", " ".join("*" + e for e in VIDEO_EXT))])
        if files:
            self._add_bgs(list(files))

    def _on_drop(self, event):
        files = [f for f in self.tk.splitlist(event.data) if f.lower().endswith(VIDEO_EXT)]
        if files:
            self._add_bgs(files)
        else:
            messagebox.showinfo("StreamClipper", "Нужны видеофайлы (mp4, mov, mkv, webm…)")

    def _add_bgs(self, files):
        self.drop_lbl.configure(text=f"Копирую {len(files)} файл(ов)…")

        def work():
            for f in files:
                dst = os.path.join(BACKGROUNDS, os.path.basename(f))
                if os.path.abspath(f) != os.path.abspath(dst):
                    try:
                        shutil.copy2(f, dst)
                    except Exception as e:
                        log(f"Не скопировал {f}: {e}")
            self.q.put(("bg_added", len(files)))
        threading.Thread(target=work, daemon=True).start()

    def _bg_files(self):
        out = []
        for e in VIDEO_EXT:
            out += glob.glob(os.path.join(BACKGROUNDS, "**", "*" + e), recursive=True)
            out += glob.glob(os.path.join(BACKGROUNDS, "**", "*" + e.upper()), recursive=True)
        return sorted(set(out), key=lambda p: os.path.basename(p).lower())

    def _refresh_bg(self):
        for w in self.bg_list.winfo_children():
            w.destroy()
        files = self._bg_files()
        self.bg_count.configure(text=f"Мои фоны · {len(files)}")
        if not files:
            ctk.CTkLabel(self.bg_list, text="Пока пусто. Добавь видео — их будет видно тут.",
                         text_color=MUTED).grid(row=0, column=0, sticky="w")
            return
        for i, f in enumerate(files):
            c = self.card(self.bg_list)
            c.grid(row=i // 4, column=i % 4, padx=6, pady=6, sticky="nsew")
            t = thumb(f, 400, 3)
            if t:
                im = Image.open(t)
                w = 190
                img = ctk.CTkImage(light_image=im, dark_image=im, size=(w, min(140, int(w * im.height / im.width))))
                self.images.append(img)
                ctk.CTkButton(c, image=img, text="", fg_color="transparent", hover_color=("gray85", "gray30"),
                              command=lambda p=f: open_path(p)).pack(padx=6, pady=(6, 2))
            name = os.path.basename(f)
            ctk.CTkLabel(c, text=name if len(name) < 26 else name[:23] + "…").pack(anchor="w", padx=10)
            bottom = ctk.CTkFrame(c, fg_color="transparent")
            bottom.pack(fill="x", padx=10, pady=(0, 8))
            try:
                info = f"{fmt_dur(probe_duration(f))} · {os.path.getsize(f) / 1e6:.0f} МБ"
            except Exception:
                info = ""
            ctk.CTkLabel(bottom, text=info, text_color=MUTED, font=ctk.CTkFont(size=12)).pack(side="left")
            ctk.CTkButton(bottom, text="Удалить", width=70, height=24, fg_color="transparent", border_width=1,
                          text_color=("#A32D2D", "#F09595"), command=lambda p=f: self._del_bg(p)).pack(side="right")

    def _del_bg(self, p):
        if messagebox.askyesno("Удалить фон", f"Удалить {os.path.basename(p)} из папки фонов?\n"
                                              "(Это копия, исходный файл не тронется.)"):
            try:
                os.remove(p)
            except OSError as e:
                messagebox.showerror("StreamClipper", str(e))
            self._refresh_bg()

    # ---------------- Ролики ----------------
    def _page_clips(self):
        pg = ctk.CTkFrame(self, fg_color="transparent")
        pg.grid_columnconfigure(0, weight=1)
        pg.grid_rowconfigure(1, weight=1)
        hdr = ctk.CTkFrame(pg, fg_color="transparent")
        hdr.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ctk.CTkLabel(hdr, text="Готовые ролики", font=ctk.CTkFont(size=18, weight="bold")).pack(side="left")
        ctk.CTkLabel(hdr, text="нажми на ролик, чтобы посмотреть", text_color=MUTED).pack(side="left", padx=12)
        ctk.CTkButton(hdr, text="Открыть папку", width=120, height=28, fg_color="transparent", border_width=1,
                      command=lambda: open_path(OUTPUT)).pack(side="right")
        self.clips_list = ctk.CTkScrollableFrame(pg, fg_color="transparent")
        self.clips_list.grid(row=1, column=0, sticky="nsew")
        return pg

    def _refresh_clips(self):
        for w in self.clips_list.winfo_children():
            w.destroy()
        dirs = [d for d in glob.glob(os.path.join(OUTPUT, "*")) if os.path.isdir(d)]
        dirs.sort(key=os.path.getmtime, reverse=True)
        if not dirs:
            ctk.CTkLabel(self.clips_list, text="Пока роликов нет. Нажми «Нарезать» на первой вкладке.",
                         text_color=MUTED).pack(anchor="w")
            return
        for d in dirs[:15]:
            c = self.card(self.clips_list)
            c.pack(fill="x", pady=8)
            h = ctk.CTkFrame(c, fg_color="transparent")
            h.pack(fill="x", padx=14, pady=(12, 4))
            ctk.CTkLabel(h, text=os.path.basename(d), font=ctk.CTkFont(size=14, weight="bold")).pack(side="left")
            ctk.CTkLabel(h, text=time.strftime("  %d.%m %H:%M", time.localtime(os.path.getmtime(d))),
                         text_color=MUTED).pack(side="left")
            z = d + ".zip"
            if os.path.exists(z):
                ctk.CTkButton(h, text="Архив .zip", width=100, height=28, fg_color="transparent", border_width=1,
                              command=lambda p=z: show_in_folder(p)).pack(side="right", padx=(8, 0))
            ctk.CTkButton(h, text="Папка", width=80, height=28, fg_color="transparent", border_width=1,
                          command=lambda p=d: open_path(p)).pack(side="right")
            grid = ctk.CTkFrame(c, fg_color="transparent")
            grid.pack(fill="x", padx=10, pady=(4, 12))
            for i, p in enumerate(sorted(glob.glob(os.path.join(d, "*.mp4")))):
                self._clip_tile(grid, p, 120).grid(row=i // 6, column=i % 6, padx=5, pady=5)

    # ---------------- Настройки ----------------
    def _page_settings(self):
        pg = ctk.CTkScrollableFrame(self, fg_color="transparent")
        pg.grid_columnconfigure(0, weight=1)
        self.set_vars = {}

        def section(title):
            c = self.card(pg)
            c.pack(fill="x", pady=8)
            c.grid_columnconfigure(1, weight=1)
            ctk.CTkLabel(c, text=title, font=ctk.CTkFont(size=15, weight="bold")).grid(
                row=0, column=0, columnspan=3, sticky="w", padx=16, pady=(14, 6))
            c._row = 1
            return c

        def slider(c, key, label, lo, hi, step, fmt="{:.0f}"):
            ctk.CTkLabel(c, text=label).grid(row=c._row, column=0, sticky="w", padx=16, pady=6)
            v = ctk.DoubleVar(value=float(self.cfg.get(key, lo)))
            val = ctk.CTkLabel(c, text=fmt.format(v.get()), width=50)
            s = ctk.CTkSlider(c, from_=lo, to=hi, number_of_steps=int(round((hi - lo) / step)), variable=v,
                              progress_color=ACCENT, button_color=ACCENT, button_hover_color=ACCENT_HOVER,
                              command=lambda x: val.configure(text=fmt.format(x)))
            s.grid(row=c._row, column=1, sticky="ew", padx=10)
            val.grid(row=c._row, column=2, padx=16)
            self.set_vars[key] = (v, float if step < 1 else int)
            c._row += 1

        def entry(c, key, label, show=None, ph=""):
            ctk.CTkLabel(c, text=label).grid(row=c._row, column=0, sticky="w", padx=16, pady=6)
            e = ctk.CTkEntry(c, show=show, placeholder_text=ph)
            if self.cfg.get(key):
                e.insert(0, str(self.cfg.get(key)))
            e.grid(row=c._row, column=1, columnspan=2, sticky="ew", padx=(10, 16), pady=6)
            self.set_vars[key] = (e, str)
            c._row += 1

        def switch(c, key, label):
            v = ctk.BooleanVar(value=bool(self.cfg.get(key)))
            ctk.CTkSwitch(c, text=label, variable=v, progress_color=ACCENT).grid(
                row=c._row, column=0, columnspan=3, sticky="w", padx=16, pady=6)
            self.set_vars[key] = (v, bool)
            c._row += 1

        c = section("Канал и ролики")
        entry(c, "channel", "Канал Twitch")
        slider(c, "clips_per_stream", "Роликов со стрима", 3, 15, 1)
        slider(c, "min_clip_seconds", "Мин. длина, сек", 8, 30, 1)
        slider(c, "max_clip_seconds", "Макс. длина, сек", 20, 90, 1)
        slider(c, "end_padding_seconds", "Запас в конце, сек", 0, 5, 0.5, "{:.1f}")
        slider(c, "chat_delay_seconds", "Задержка чата, сек", 2, 15, 1)
        c._row += 1

        c = section("Картинка")
        slider(c, "top_height", "Высота стримера (из 1920)", 700, 1200, 10)
        slider(c, "top_zoom", "Приближение лица", 1.0, 1.8, 0.05, "{:.2f}")
        slider(c, "subtitle_size", "Размер субтитров", 50, 140, 1)
        switch(c, "subtitle_uppercase", "Субтитры ЗАГЛАВНЫМИ")
        ctk.CTkLabel(c, text="Где субтитры").grid(row=c._row, column=0, sticky="w", padx=16, pady=(6, 14))
        self.pos_names = {"middle": "На стыке", "bottom": "Внизу", "top": "Вверху"}
        self.pos_seg = ctk.CTkSegmentedButton(c, values=list(self.pos_names.values()), selected_color=ACCENT,
                                              selected_hover_color=ACCENT_HOVER)
        self.pos_seg.set(self.pos_names.get(self.cfg.get("subtitle_position", "middle"), "На стыке"))
        self.pos_seg.grid(row=c._row, column=1, sticky="w", padx=10, pady=(6, 14))
        c._row += 1

        c = section("Дополнительно")
        entry(c, "anthropic_api_key", "Ключ Claude API", show="•", ph="необязательно — моменты будет выбирать ИИ")
        slider(c, "watch_interval_minutes", "Проверять стримы раз в, мин", 5, 60, 5)
        self.autostart_var = ctk.BooleanVar(value=self._autostart_on())
        ctk.CTkSwitch(c, text="Запускать вместе с Windows (свёрнутой)", variable=self.autostart_var,
                      progress_color=ACCENT, command=self._toggle_autostart).grid(
            row=c._row, column=0, columnspan=3, sticky="w", padx=16, pady=(6, 14))
        c._row += 1

        bar = ctk.CTkFrame(pg, fg_color="transparent")
        bar.pack(fill="x", pady=10)
        ctk.CTkButton(bar, text="Сохранить", height=40, width=160, fg_color=ACCENT, hover_color=ACCENT_HOVER,
                      font=ctk.CTkFont(size=14, weight="bold"), command=self._save_settings).pack(side="left")
        self.saved_lbl = ctk.CTkLabel(bar, text="", text_color=OK)
        self.saved_lbl.pack(side="left", padx=14)
        return pg

    def _save_settings(self):
        new = {}
        for key, (w, typ) in self.set_vars.items():
            v = w.get()
            if typ is int:
                v = int(round(float(v)))
            elif typ is float:
                v = round(float(v), 2)
            elif typ is bool:
                v = bool(v)
            else:
                v = str(v).strip()
            new[key] = v
        inv = {v: k for k, v in self.pos_names.items()}
        new["subtitle_position"] = inv.get(self.pos_seg.get(), "middle")
        if new["min_clip_seconds"] >= new["max_clip_seconds"]:
            new["min_clip_seconds"] = max(5, new["max_clip_seconds"] - 5)
        if not new.get("channel"):
            new["channel"] = self.cfg["channel"]
        save_config(new)
        self.cfg = load_config()
        self.chan_lbl.configure(text=self.cfg["channel"])
        self.avatar.configure(text=self.cfg["channel"][:1].upper())
        self.saved_lbl.configure(text="Сохранено ✓")
        self.after(2500, lambda: self.saved_lbl.configure(text=""))

    def _startup_lnk(self):
        return os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu", "Programs",
                            "Startup", "StreamClipper.lnk")

    def _autostart_on(self):
        return os.name == "nt" and os.path.exists(self._startup_lnk())

    def _toggle_autostart(self):
        if os.name != "nt":
            return
        lnk = self._startup_lnk()
        if self.autostart_var.get():
            exe = os.path.join(ROOT, "StreamClipper.exe")
            if os.path.exists(exe):
                target, args = exe, "--minimized"
            else:
                target = sys.executable
                args = f'"{os.path.join(APP_DIR, "gui.py")}" --minimized'
            ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK);"
                  "$s.TargetPath=$env:TGT;$s.Arguments=$env:ARGS;$s.WorkingDirectory=$env:WD;$s.Save()")
            env = dict(os.environ, LNK=lnk, TGT=target, ARGS=args, WD=ROOT)
            subprocess.run(["powershell", "-NoProfile", "-Command", ps], env=env, creationflags=NO_WINDOW)
        else:
            try:
                os.remove(lnk)
            except OSError:
                pass

    # ---------------- фоновые задачи ----------------
    def _check_update(self):
        new = updater.check(self.cfg)
        if new:
            self.q.put(("update", new))

    def _do_update(self):
        if self.job and self.job.is_alive():
            messagebox.showinfo("StreamClipper", "Дождись окончания нарезки, потом обнови.")
            return
        self.update_btn.configure(text="Обновляю…", state="disabled")

        def work():
            try:
                updater.apply(self.cfg)
                self.q.put(("updated", None))
            except Exception as e:
                self.q.put(("update_fail", str(e)))
        threading.Thread(target=work, daemon=True).start()

    def _status_loop(self):
        import source as src_mod
        while True:
            ch = self.cfg.get("channel", "")
            try:
                live = src_mod.is_live(ch)
                self.q.put(("status", "🔴 Сейчас в эфире" if live else "Офлайн"))
                if (self.cfg.get("watch_enabled") and not live and not (self.job and self.job.is_alive())
                        and time.time() - self.last_watch_check > 60 * int(self.cfg.get("watch_interval_minutes", 20))):
                    self.last_watch_check = time.time()
                    import main
                    url = src_mod.latest_vod_url(ch)
                    vid = src_mod.vod_id_from(url) if url else None
                    if vid and vid not in main._state():
                        log(f"Нашёл новый стрим: {url}")
                        self.q.put(("autostart", url))
            except Exception as e:
                self.q.put(("status", "Не удалось проверить статус"))
                log(f"Проверка канала: {e}")
            time.sleep(120)

    def _poll(self):
        try:
            while True:
                kind, data = self.q.get_nowait()
                if kind == "log":
                    self.logbox.configure(state="normal")
                    self.logbox.insert("end", data + "\n")
                    lines = int(self.logbox.index("end-1c").split(".")[0])
                    if lines > 400:
                        self.logbox.delete("1.0", f"{lines - 400}.0")
                    self.logbox.see("end")
                    self.logbox.configure(state="disabled")
                elif kind == "progress":
                    frac, stage, text = data
                    if stage == "clip":
                        self._fill_recent()
                    else:
                        self.pbar.set(frac)
                        if text:
                            self.stage_lbl.configure(text=text)
                        order = ["audio", "chat", "moments", "transcribe", "render", "done"]
                        if stage in order:
                            idx = order.index(stage)
                            for k, (l, t) in self.step_lbls.items():
                                i = order.index(k)
                                if i < idx:
                                    l.configure(text="✓ " + t, text_color=OK)
                                elif i == idx:
                                    l.configure(text="● " + t, text_color=("gray10", "gray95"))
                        if 0.03 < frac < 1 and getattr(self, "started", None):
                            left = (time.time() - self.started) * (1 - frac) / frac
                            self.eta_lbl.configure(text=f"осталось ≈ {max(1, int(left // 60))} мин")
                elif kind == "done":
                    self.go_btn.configure(text="Нарезать", fg_color=ACCENT, hover_color=ACCENT_HOVER)
                    self.eta_lbl.configure(text="")
                    if data:
                        self.stage_lbl.configure(text="Готово! Ролики во вкладке «Ролики»")
                        self.pbar.set(1)
                    elif CANCEL.is_set():
                        self.stage_lbl.configure(text="Остановлено")
                    else:
                        self.stage_lbl.configure(text="Не получилось — смотри текст ниже")
                    self._fill_recent()
                elif kind == "status":
                    self.status_lbl.configure(text=data)
                elif kind == "autostart":
                    self.start_job(data)
                elif kind == "bg_added":
                    self.drop_lbl.configure(text=f"Добавлено: {data}. Можно кидать ещё.")
                    self._refresh_bg()
                elif kind == "update":
                    self.update_lbl.configure(text=f"Есть обновление {data}")
                    self.update_box.pack(side="bottom", fill="x", padx=10, pady=10)
                elif kind == "updated":
                    if messagebox.askyesno("StreamClipper", "Обновление установлено. Перезапустить программу?"):
                        updater.restart()
                    self.update_btn.configure(text="Перезапусти программу")
                elif kind == "update_fail":
                    self.update_btn.configure(text="Обновить", state="normal")
                    messagebox.showerror("StreamClipper", "Не получилось обновить:\n" + data)
        except queue.Empty:
            pass
        self.after(100, self._poll)


def main():
    try:
        App().mainloop()
    except Exception:
        err = traceback.format_exc()
        os.makedirs(WORK, exist_ok=True)
        with open(os.path.join(WORK, "crash.txt"), "w", encoding="utf-8") as f:
            f.write(err)
        try:
            messagebox.showerror("StreamClipper", "Программа упала. Текст ошибки в temp\\crash.txt\n\n" + err[-800:])
        except Exception:
            pass


if __name__ == "__main__":
    main()
