"""YouTube: сведения о видео, скачивание готовых клипов, обход «подтвердите, что вы не бот», обновление загрузчика."""
import os
import platform
import re
import subprocess
import sys
import threading
import time

from util import CANCEL, NO_WINDOW, WORK, Cancelled, ffmpeg_bin, log, probe_duration, run, video_encoder_args

MAX_CLIP = 300  # длиннее — это уже не клип, а целое видео
LINK = re.compile(r"https?://(?:(?:www|m|music)\.)?(?:youtube\.com/(?:clip/|shorts/|live/|embed/|watch\?)|youtu\.be/)\S+", re.I)
BOT_HELP = ("YouTube решил, что это бот, и не отдаёт видео. Что можно сделать:\n"
            "• выключи VPN/прокси и попробуй ещё раз;\n"
            "• зайди на youtube.com в браузере Firefox (или Chrome/Edge, закрыв его) — программа возьмёт оттуда вход;\n"
            "• перезапусти программу — она уже обновляет загрузчик YouTube.")


class BadClip(Exception):
    """Этот клип не взять, причина понятна — объясняем и идём дальше."""


class Blocked(BadClip):
    """YouTube принял нас за бота — остальные ссылки тоже не отдаст."""


def is_link(url):
    return bool(LINK.fullmatch(str(url or "")))


def options(**more):
    """Общие настройки загрузчика. Без Deno (он решает задачки YouTube) часть видео не отдаётся; ставится вместе с программой."""
    o = {"quiet": True, "no_warnings": True, "noprogress": True, "socket_timeout": 30, "noplaylist": True, "retries": 5}
    try:
        import deno
        o["js_runtimes"] = {"deno": {"path": deno.find_deno_bin()}}
    except Exception:  # не установился — загрузчик попробует обойтись без него
        pass
    return {**o, **more}


def bot(msg):
    m = str(msg).lower()
    return "not a bot" in m or "sign in to confirm" in m or "cookies" in m and "youtube" in m


def extract(url, base):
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
            if not bot(str(e)):  # другая ошибка (нет видео, нет сети) — дальше пробовать нет смысла
                if i == 0:
                    raise
    raise first


class _QuietLog:
    def debug(self, m): pass
    def info(self, m): pass
    def warning(self, m): pass
    def error(self, m): pass


_YT_UPD = {"done": False}
# yt-dlp[default] — вместе с решателем задачек YouTube (версии должны совпадать), deno — чем его запускать
PACKAGES = ["yt-dlp[default]"] + (["deno"] if sys.platform == "win32" and platform.machine().upper() == "AMD64" else [])


def update_soon(force=False):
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
            r = subprocess.run([py, "-m", "pip", "install", "-q", "-U", "--no-cache-dir", *PACKAGES],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW,
                               timeout=600)
            if r.returncode == 0:
                os.makedirs(WORK, exist_ok=True)
                open(mark, "w").close()
        except Exception:
            pass
    threading.Thread(target=go, daemon=True).start()


def _bad(e):
    """Ошибка загрузчика → понятная причина."""
    if bot(e) and "your age" not in str(e).lower():
        update_soon(force=True)
        return Blocked(BOT_HELP)
    return BadClip(_why(e))


def _why(e):
    m = str(e).lower()
    for keys, text in ((("private",), "видео закрытое"), (("unavailable", "removed", "terminated", "not exist", "404", "unable to find"), "видео не найдено или удалено"),
                       (("age", "inappropriate"), "видео с ограничением по возрасту"), (("country", "region", "location"), "видео недоступно в твоей стране"),
                       (("members", "premium", "payment"), "видео только для спонсоров канала"),
                       (("urlopen", "getaddrinfo", "timed out", "timeout", "connection", "resolve"), "нет связи с YouTube")):
        if any(k in m for k in keys):
            return text
    return re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "").strip()[:200]


def _headers(f):
    h = "".join(f"{k}: {v}\r\n" for k, v in (f.get("http_headers") or {}).items())
    return ["-headers", h] if h and str(f.get("url", "")).startswith("http") else []


def _ready(path):
    """Видео H.264 и звук AAC: такое понимают и монтаж, и редактор."""
    exe = os.path.join(os.path.dirname(ffmpeg_bin()), "ffprobe" + (".exe" if os.name == "nt" else ""))
    r = subprocess.run([exe if os.path.exists(exe) else "ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name",
                        "-of", "csv=p=0", path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW, timeout=60)
    got = {tuple(reversed(x.strip().split(",")[:2])) for x in r.stdout.decode("utf-8", "replace").splitlines() if x.strip()}
    return got


def fetch(url, out, work, step=lambda p: None):
    """Скачивает клип в out (mp4). Возвращает {"title", "channel", "duration"}. Непонятное — BadClip с причиной."""
    import yt_dlp
    # res — меньшая сторона, поэтому вертикальные Shorts тоже берутся в 1080
    base = options(format="bv*+ba/b", format_sort=["res:1080", "fps:60", "vcodec:h264", "acodec:m4a"])
    try:
        info, base = extract(url, base)
    except Exception as e:
        raise _bad(e)
    if info.get("is_live"):
        raise BadClip("это прямой эфир, он ещё идёт")
    a, b = info.get("section_start"), info.get("section_end")
    whole = float(info.get("duration") or 0)
    dur = float(b) - float(a) if a is not None and b else whole
    if dur > MAX_CLIP:
        raise BadClip(f"видео идёт {int(dur // 60)} мин, а клип может быть до {MAX_CLIP // 60} мин. На YouTube под видео есть кнопка «Создать клип»: вставь ссылку на него")
    enc = [*video_encoder_args("intermediate"), "-c:a", "aac", "-b:a", "192k"]
    tail = ["-movflags", "+faststart", "-f", "mp4", out]
    if a is not None and b:
        # клип — кусочек длинного видео: берём с сайта только его
        for again in (False, True):
            fs = info.get("requested_formats") or [info]
            cmd = [ffmpeg_bin(), "-y", "-v", "error"]
            for f in fs:
                cmd += [*_headers(f), "-ss", f"{float(a):.3f}", "-t", f"{dur:.3f}", "-i", f["url"]]
            try:
                run([*cmd, "-map", "0:v:0", "-map", f"{len(fs) - 1}:a:0", *enc, *tail])
                break
            except Cancelled:
                raise
            except Exception:
                if again:
                    raise BadClip("YouTube не отдал этот кусочек видео, попробуй ещё раз чуть позже")
                try:
                    info, base = extract(url, base)  # адреса видео живут недолго — берём свежие
                except Exception as e:
                    raise _bad(e)
    else:
        last = {"p": -1}

        def hook(d):
            if CANCEL.is_set():
                raise Cancelled()
            tot = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            p = int(d.get("downloaded_bytes", 0) * 100 / tot) if tot else 0
            if d.get("status") == "downloading" and p != last["p"]:
                last["p"] = p
                step(min(1.0, p / 100))
        raw = os.path.join(work, "yt_raw")
        for f in os.listdir(work):
            if f.startswith("yt_raw"):
                os.remove(os.path.join(work, f))
        box = {}

        def dl():
            try:
                with yt_dlp.YoutubeDL(dict(base, outtmpl=raw + ".%(ext)s", progress_hooks=[hook], logger=_QuietLog(), merge_output_format="mkv",
                                           http_chunk_size=10 * 1048576, ffmpeg_location=os.path.dirname(ffmpeg_bin()))) as y:
                    y.download([url])
            except BaseException as e:  # noqa
                box["err"] = e
        t = threading.Thread(target=dl, daemon=True)
        t.start()
        while t.is_alive():  # «Остановить» срабатывает сразу
            t.join(.5)
            if CANCEL.is_set():
                raise Cancelled()
        if "err" in box:
            raise _bad(box["err"])
        got = [os.path.join(work, f) for f in os.listdir(work) if f.startswith("yt_raw") and not f.endswith((".part", ".ytdl"))]
        if not got:
            raise BadClip("видео не скачалось")
        src = max(got, key=os.path.getsize)
        kinds = _ready(src)
        if not any(k == "audio" for k, _ in kinds):
            os.remove(src)
            raise BadClip("в видео нет звука")
        run([ffmpeg_bin(), "-y", "-v", "error", "-i", src, "-map", "0:v:0", "-map", "0:a:0",
             *(["-c", "copy"] if {("video", "h264"), ("audio", "aac")} <= kinds else enc), *tail])
        os.remove(src)
    real = probe_duration(out)
    if real < 2:
        raise BadClip("клип пустой или слишком короткий")
    return {"title": info.get("title") or "клип", "channel": info.get("channel") or info.get("uploader") or "", "duration": real}
