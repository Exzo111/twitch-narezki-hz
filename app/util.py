"""Общие функции: пути, настройки, запуск ffmpeg, лог."""
import json
import os
import re
import shutil
import subprocess
import sys
import time
import warnings

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
warnings.filterwarnings("ignore")

APP_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(APP_DIR)
TOOLS = os.path.join(ROOT, "tools")
FONTS = os.path.join(ROOT, "fonts")
BACKGROUNDS = os.path.join(ROOT, "фоны")
OUTPUT = os.path.join(ROOT, "готовые_ролики")
STREAMER_BG = os.path.join(BACKGROUNDS, "стримеры")  # фоны/стримеры/<ник> — свои фоны стримера, в общие не попадают
ICONS = os.path.join(ROOT, "значки")  # свои значки для плашки со ссылкой
WORK = os.path.join(ROOT, "temp")

DEFAULTS = {
    "channel": "",
    "clips_per_stream": 8,
    "min_clip_seconds": 12,
    "max_clip_seconds": 45,
    "language": "ru",
    "whisper_model": "large-v3-turbo",
    "background": "folder",
    "top_height": 960,
    "game_layout": "auto",  # стример играет: вебка сверху, игра снизу; off — всегда следить за лицом
    "top_zoom": 1.0,
    "subtitle_font": "Arial Black",
    "subtitle_size": 92,
    "subtitle_uppercase": True,
    "subtitle_color": "FFFFFF",
    "subtitle_position": "middle",
    "chat_delay_seconds": 6,
    "end_padding_seconds": 1.5,
    "max_quality": 1080,
    "anthropic_api_key": "",
    "ai_provider": None,  # нейросеть (ai.py): openai, claude, gemini, deepseek, grok, other; "" — выключена
    "ai_keys": {},
    "ai_models": {},  # пусто — самая новая подходящая модель
    "ai_url": "",
    "ai_vision": True,
    "watch_interval_minutes": 20,
    "keep_temp_files": False,
    "animations": [],
    "balls": [],
    "balls_prepare": False,
    "update_repo": "Exzo111/twitch-narezki-hz",
    "watch_enabled": False,
    "watch_who": None,  # за кем следить; None — за всеми
    "open_folder_when_done": True,
    "mute_swears": True,
    "project_keep_days": 14,
    "telegram_enabled": False,
    "telegram_token": "",
    "telegram_chat_id": None,
    "notify_windows": True,
    "twitch_client_id": "",
    "twitch_client_secret": "",
    "use_viewer_clips": True,
    "deep_pick": True,
    "variety": "some",
    "target_mb": 16,
    "smooth": "off",
    "glow": 0,
    "clarity": 0,
    "zoom_moments": False,
    "cut_pauses": True,
    "speaker_switch": True,
    "hook_enabled": False,
    "hook_seconds": 1.6,
    "chat_overlay": True,
    "parts_enabled": True,
    "channels": [],
    "speaker_speed": 5,
    "subtitle_quality": "good",
    "subtitle_dictionary": "",
    "max_pause": 0.5,
    "yt_minutes": 10,
    "subtitle_words": 1,
    "subtitle_highlight": "FFE14D",
    "subtitle_offset": 0,
    "subtitle_outline": 8,
    "chat_size": 40,
    "chat_pos": "lb",
    "chat_rows": 3,
    "chat_seconds": 2.6,
    "chat_bg": 55,
    "chat_max": 14,
    "link_on": False,  # плашка со ссылкой на экране (link.py)
    "link_text": "twitch: {ник}",
    "link_icon": "twitch",
    "link_style": "plain",
    "link_color": "FFFFFF",
    "link_outline": 11,  # толщина обводки, % от размера
    "link_outline_color": "000000",
    "link_text_fade": 0,  # прозрачность, %
    "link_icon_fade": 0,
    "link_pos": "seam",
    "link_size": 50,
    "link_x": 0,
    "link_y": 0,
    "note_on": False,  # своя надпись на экране (note.py)
    "note_text": "",
    "note_font": "arial",
    "note_size": 64,
    "note_color": "FFFFFF",
    "note_style": "plain",
    "note_outline": 10,  # % от размера
    "note_outline_color": "000000",
    "note_plate_color": "000000",
    "note_fade": 0,  # прозрачность, %
    "note_upper": False,
    "note_align": "center",
    "note_angle": 0,
    "note_pos": "top",
    "note_x": 0,
    "note_y": 0,
    "note_when": "all",  # all — весь ролик, start — начало, end — конец
    "note_secs": 4,
    "profiles": {},  # разделы стримеров: {ник: {own, own_bg, balls, game_frame, cfg}}
}


import threading

VERSION_FILE = os.path.join(APP_DIR, "version.txt")
class _Cancel(threading.Event):
    """«Остановить» касается только нарезки. Редактор и отправка по кнопке работают в своих потоках и на неё не смотрят:
    иначе после остановки ни один ролик не пересобирался бы до следующей нарезки."""
    _free = threading.local()

    def ignore(self):
        self._free.on = True

    def is_set(self):
        return super().is_set() and not getattr(self._free, "on", False)


CANCEL = _Cancel()
_LOG_HOOKS = []
_PROGRESS_HOOKS = []


class Cancelled(Exception):
    pass


def app_version():
    try:
        with open(VERSION_FILE, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return "0"


def add_log_hook(fn):
    _LOG_HOOKS.append(fn)


def add_progress_hook(fn):
    _PROGRESS_HOOKS.append(fn)


def log(msg):
    stamp = time.strftime("%H:%M:%S")
    line = f"[{stamp}] {msg}"
    try:
        print(line, flush=True)
    except Exception:
        pass
    for h in _LOG_HOOKS:
        try:
            h(line)
        except Exception:
            pass


def progress(frac, stage, text=""):
    """frac 0..1, stage: audio/chat/moments/transcribe/render/done"""
    for h in _PROGRESS_HOOKS:
        try:
            h(frac, stage, text)
        except Exception:
            pass


def check_cancel():
    if CANCEL.is_set():
        raise Cancelled()


_CFG_LOCK = threading.Lock()


def read_json(path, default=None):
    """Читает JSON; если файл пустой или битый — возвращает default, а не роняет программу."""
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


# ---------- порядок в папке программы: служебное прячем, на виду только нужное ----------
VISIBLE_ITEMS = {"StreamClipper.exe", "готовые_ролики", "фоны"}
HIDDEN_ITEMS = [".venv", "app", "fonts", "python", "temp", "tools", "relay", "_setup_tmp", ".gitattributes",
                ".gitignore", "config.json", "config.json.bak", "config.broken.json", "ratings.json", "README.md", "CLAUDE.md", "setup.log",
                "значки", "НАРЕЗАТЬ_ПОСЛЕДНИЙ_СТРИМ.bat", "ОБНОВИТЬ.bat", "СЛЕДИТЬ_ЗА_СТРИМАМИ.bat", "УСТАНОВКА.bat",
                "StreamClipperSetup.exe", "ИНСТРУКЦИЯ.txt"]


def set_hidden(path, on=True):
    """Скрытый файл/папка в Windows (как в Проводнике: Свойства → Скрытый)."""
    if os.name != "nt" or not os.path.exists(path):
        return
    try:
        import ctypes
        k = ctypes.windll.kernel32
        attrs = k.GetFileAttributesW(str(path))
        if attrs == 0xFFFFFFFF:
            return
        new = (attrs | 0x2) if on else (attrs & ~0x2)
        if new != attrs:
            k.SetFileAttributesW(str(path), new)
    except Exception:
        pass


def is_hidden(path):
    if os.name != "nt" or not os.path.exists(path):
        return False
    try:
        import ctypes
        attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))
        return attrs != 0xFFFFFFFF and bool(attrs & 0x2)
    except Exception:
        return False


def tidy_root():
    """Прячет служебные файлы и папки — в папке программы видно только exe, ролики и фоны."""
    for name in HIDDEN_ITEMS:
        set_hidden(os.path.join(ROOT, name), True)


def write_json(path, data):
    """Пишет JSON надёжно: сначала во временный файл, потом подменяет — файл никогда не остаётся пустым."""
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    hidden = is_hidden(path)
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    for k in range(20):  # файл на миг занят другой программой (антивирус, соседний процесс) — пробуем ещё
        try:
            os.replace(tmp, path)
            break
        except PermissionError:
            if k == 19:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                raise
            time.sleep(.1)
    if hidden:
        set_hidden(path, True)


def _read_user_config():
    path = os.path.join(ROOT, "config.json")
    user = busy = None
    for _ in range(20):
        try:
            with open(path, encoding="utf-8-sig") as f:
                user = json.load(f)
            busy = None
            break
        except FileNotFoundError:  # настроек ещё нет; но если есть запасная копия — берём её
            bak = read_json(path + ".bak")
            return bak if isinstance(bak, dict) else {}
        except OSError as e:  # файл на миг занят — это не поломка, подождём
            busy = e
            time.sleep(.1)
        except ValueError:
            break
    if isinstance(user, dict):
        return user
    if busy is not None:  # так и не открылся: ничего не трогаем, чтобы не затереть настройки
        bak = read_json(path + ".bak")
        if isinstance(bak, dict):
            return bak
        raise busy
    # файл настроек испорчен (например, компьютер выключился во время записи) — берём запасную копию
    bak = read_json(path + ".bak")
    try:
        os.replace(path, os.path.join(ROOT, "config.broken.json"))
    except OSError:
        pass
    if isinstance(bak, dict):
        write_json(path, bak)
        return bak
    return {}


def load_config():
    cfg = dict(DEFAULTS)
    with _CFG_LOCK:
        user = _read_user_config()
    cfg.update({k: v for k, v in user.items() if not k.startswith("_")})
    if "curves" in (cfg.get("balls") or []):  # «Узоры» заменены на «Битву цветов» — галочка переходит к ней
        cfg["balls"] = list(dict.fromkeys("battle" if k == "curves" else k for k in cfg["balls"]))
    return cfg


def clean_nick(s):
    """Ник из ника, @ника или ссылки на канал."""
    import re
    s = str(s or "").strip().lower().split("?")[0]
    m = re.search(r"twitch\.tv/([^/]+)", s)  # из ссылки берём именно ник: twitch.tv/ник/videos, /schedule…
    s = (m.group(1) if m else s.rstrip("/").split("/")[-1]).lstrip("@")
    return re.sub(r"[^\w.-]+", "", s).strip(".")


def for_streamer(cfg, nick):
    """Настройки раздела стримера поверх общих. Раздела нет или он без своих настроек — остаются общие."""
    nick = clean_nick(nick)
    if not nick:
        return dict(cfg)
    p = (cfg.get("profiles") or {}).get(nick) or {}
    out = {**cfg, "_streamer": nick}
    if p.get("own"):
        out.update(p.get("cfg") or {})
    if p.get("own_bg"):
        out["balls"] = list(p.get("balls") or [])
        out["_bg_dir"] = os.path.join(STREAMER_BG, nick)
    if p.get("game_frame"):
        out["game_frame"] = p["game_frame"]
    return out


def all_balls(cfg):
    """Сцены с шариками, отмеченные хоть где-то: в общих фонах или в разделах стримеров."""
    on = list(cfg.get("balls") or [])
    for p in (cfg.get("profiles") or {}).values():
        if p.get("own_bg"):
            on += [k for k in p.get("balls") or [] if k not in on]
    return on


def save_config(cfg):
    path = os.path.join(ROOT, "config.json")
    with _CFG_LOCK:  # два потока не пишут настройки одновременно
        data = _read_user_config()
        data.update(cfg)
        write_json(path, data)
        try:
            write_json(path + ".bak", data)
        except OSError:
            pass


def remove_config_keys(keys):
    path = os.path.join(ROOT, "config.json")
    with _CFG_LOCK:
        data = _read_user_config()
        for k in keys:
            data.pop(k, None)
        write_json(path, data)
        try:
            write_json(path + ".bak", data)
        except OSError:
            pass


def _tool(name):
    exe = name + (".exe" if os.name == "nt" else "")
    for cand in (os.path.join(TOOLS, "ffmpeg", "bin", exe), os.path.join(TOOLS, exe)):
        if os.path.exists(cand):
            return cand
    found = shutil.which(name)
    if found:
        return found
    return None


def _add_tools_to_path():
    """Кладём наш ffmpeg в PATH: часть проверок yt-dlp ищет ffmpeg только там (например, при скачивании куска видео)."""
    for d in (os.path.join(TOOLS, "ffmpeg", "bin"), TOOLS):
        if os.path.isdir(d) and d not in os.environ.get("PATH", "").split(os.pathsep):
            os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")


_add_tools_to_path()


def ffmpeg_bin():
    p = _tool("ffmpeg")
    if not p:
        raise SystemExit("Не найден ffmpeg. Запусти установщик StreamClipperSetup.exe ещё раз — он докачает.")
    return p


def ffprobe_bin():
    p = _tool("ffprobe")
    if not p:
        raise SystemExit("Не найден ffprobe. Запусти установщик StreamClipperSetup.exe ещё раз — он докачает.")
    return p


def chat_tool():
    return _tool("TwitchDownloaderCLI")


NO_WINDOW = 0x08000000 if os.name == "nt" else 0


RUNNING = {}  # что сейчас запущено — для temp/hang.txt


def awake(on):
    """Не давать Windows заснуть во время нарезки: после сна связь с Twitch оборвана, а нарезка стоит. Экран гаснуть может."""
    if os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(0x80000001 if on else 0x80000000))
    except Exception:
        pass


def run(cmd, cwd=None, quiet=True, grow=None, stall=180, limit=0):
    """Запускает команду, при ошибке показывает хвост вывода. grow — файл, который должен расти:
    не растёт stall секунд — команда зависла, прерываем (дальше её попробуют ещё раз). limit — больше скольки секунд не ждать вообще."""
    check_cancel()
    p = subprocess.Popen(cmd, cwd=cwd, creationflags=NO_WINDOW, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         encoding="utf-8", errors="replace")
    RUNNING[p.pid] = re.sub(r"\?\S+", "", " ".join(map(str, cmd)))[:600]  # без хвостов ссылок: там подписи
    size, idle, spent = -1, 0, 0  # считаем свои полсекунды, а не часы: сон компьютера — не зависание
    try:
        while True:  # ждём, но каждые полсекунды проверяем «Остановить»
            try:
                out, _ = p.communicate(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                if CANCEL.is_set():
                    p.kill()
                    p.communicate()
                    raise Cancelled()
                spent += 1
                if limit and spent > limit * 2:
                    p.kill()
                    p.communicate()
                    raise RuntimeError(f"не дождался за {limit // 60} мин: {os.path.basename(str(cmd[0]))}")
                if grow:
                    try:
                        now = os.path.getsize(grow)
                    except OSError:
                        now = -1
                    size, idle = now, idle + 1 if now == size else 0
                    if idle > stall * 2:
                        p.kill()
                        p.communicate()
                        raise RuntimeError(f"Команда зависла ({stall} сек без движения): {os.path.basename(str(grow))}")
    finally:
        RUNNING.pop(p.pid, None)
    if p.returncode != 0:
        tail = "\n".join((out or "").strip().splitlines()[-25:])
        raise RuntimeError(f"Команда завершилась с ошибкой (код {p.returncode}):\n{' '.join(map(str, cmd[:6]))} ...\n{tail}")
    if not quiet:
        print(out)
    return out


def probe_duration(path):
    out = run([ffprobe_bin(), "-v", "error", "-show_entries", "format=duration",
               "-of", "default=nw=1:nk=1", path])
    try:
        return float(out.strip())
    except ValueError:
        return 0.0


def probe_size(path):
    out = run([ffprobe_bin(), "-v", "error", "-select_streams", "v:0", "-show_entries",
               "stream=width,height", "-of", "csv=p=0", path])
    w, h = out.strip().split(",")[:2]
    return int(w), int(h)


_ENCODER = None


def has_nvidia():
    """Есть ли драйвер NVIDIA (без него библиотеки CUDA не нужны)."""
    if os.name != "nt":
        return False
    return os.path.exists(os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "System32", "nvcuda.dll"))


_ENC_NAMES = {"h264_nvenc": "видеокарта NVIDIA (NVENC)", "h264_amf": "видеокарта AMD (AMF)",
              "h264_qsv": "видеокарта Intel (Quick Sync)", "libx264": "процессор (x264)"}


def _detect_encoder():
    for enc in ("h264_nvenc", "h264_amf", "h264_qsv"):
        extra = ["-pix_fmt", "nv12"] if enc == "h264_qsv" else []
        try:
            subprocess.run([ffmpeg_bin(), "-v", "error", "-f", "lavfi", "-i", "color=black:s=320x240:d=0.2",
                            "-c:v", enc, *extra, "-f", "null", "-"],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=NO_WINDOW, timeout=20)
            return enc
        except Exception:
            continue
    return "libx264"


def encoder():
    global _ENCODER
    if _ENCODER is None:
        _ENCODER = _detect_encoder()
        log(f"Кодирование видео: {_ENC_NAMES[_ENCODER]}")
    return _ENCODER


def render_parallel():
    """Сколько роликов монтировать одновременно: видеокарта тянет 3, процессор — по числу ядер."""
    enc = encoder()
    if enc == "h264_nvenc":
        return 3
    if enc in ("h264_amf", "h264_qsv"):
        return 2
    return max(1, min(3, (os.cpu_count() or 4) // 6))


def video_encoder_args(quality="final", bitrate=None):
    """Кодировщик видеокарты (NVIDIA, AMD или Intel), если он есть, иначе x264 на процессоре."""
    enc = encoder()
    cq = "19" if quality == "final" else "17"
    if bitrate:
        # готовый ролик под заданный размер: средний битрейт + потолок, чтобы файл не раздувался
        kb = int(bitrate // 1000)
        rate = ["-b:v", f"{kb}k", "-maxrate", f"{int(kb * 2.5)}k", "-bufsize", f"{kb * 4}k"]
        if enc == "h264_nvenc":
            return ["-c:v", "h264_nvenc", "-preset", "p6", "-tune", "hq", "-rc", "vbr", "-multipass", "fullres",
                    "-spatial-aq", "1", "-temporal-aq", "1", *rate, "-profile:v", "high", "-pix_fmt", "yuv420p"]
        if enc == "h264_amf":
            return ["-c:v", "h264_amf", "-quality", "quality", "-rc", "vbr_peak", *rate, "-profile:v", "high",
                    "-pix_fmt", "yuv420p"]
        if enc == "h264_qsv":
            return ["-c:v", "h264_qsv", "-preset", "slower", *rate, "-profile:v", "high", "-pix_fmt", "nv12"]
        return ["-c:v", "libx264", "-preset", "medium", *rate, "-profile:v", "high", "-pix_fmt", "yuv420p"]
    if enc == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", cq, "-b:v", "0", "-pix_fmt", "yuv420p"]
    if enc == "h264_amf":
        return ["-c:v", "h264_amf", "-quality", "quality", "-rc", "cqp", "-qp_i", cq, "-qp_p", str(int(cq) + 2),
                "-pix_fmt", "yuv420p"]
    if enc == "h264_qsv":
        return ["-c:v", "h264_qsv", "-preset", "medium", "-global_quality", cq, "-pix_fmt", "nv12"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", cq, "-pix_fmt", "yuv420p"]


def requirements_for_this_pc(path):
    """requirements.txt без библиотек NVIDIA, если видеокарты NVIDIA нет (экономия ~2 ГБ)."""
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    if has_nvidia():
        return path
    out = os.path.join(WORK, "requirements_no_nvidia.txt")
    os.makedirs(WORK, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write("\n".join(l for l in lines if not l.strip().lower().startswith("nvidia-")) + "\n")
    return out


def ensure_dirs():
    for d in (OUTPUT, WORK, BACKGROUNDS, FONTS):
        os.makedirs(d, exist_ok=True)


def setup_cuda_dlls():
    """На Windows подключает библиотеки CUDA из pip-пакетов nvidia-*, чтобы Whisper работал на видеокарте."""
    if os.name != "nt":
        return
    import site
    dirs = []
    roots = list(site.getsitepackages()) + [site.getusersitepackages()]
    roots += [p for p in sys.path if p.lower().endswith("site-packages")]  # переносной Python (папка python\)
    for sp in dict.fromkeys(roots):
        nv = os.path.join(sp, "nvidia")
        if os.path.isdir(nv):
            for sub in os.listdir(nv):
                b = os.path.join(nv, sub, "bin")
                if os.path.isdir(b):
                    dirs.append(b)
    for d in dirs:
        try:
            os.add_dll_directory(d)
        except Exception:
            pass
    if dirs:
        os.environ["PATH"] = os.pathsep.join(dirs) + os.pathsep + os.environ.get("PATH", "")


def is_windows():
    return sys.platform.startswith("win")
