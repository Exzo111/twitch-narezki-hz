"""YouTube (для фонов по ссылке): сведения о видео, обход «подтвердите, что вы не бот», обновление загрузчика."""
import os
import platform
import subprocess
import sys
import threading
import time

from util import NO_WINDOW, WORK, log

BOT_HELP = ("YouTube решил, что это бот, и не отдаёт видео. Что можно сделать:\n"
            "• выключи VPN/прокси и попробуй ещё раз;\n"
            "• зайди на youtube.com в браузере Firefox (или Chrome/Edge, закрыв его) — программа возьмёт оттуда вход;\n"
            "• перезапусти программу — она уже обновляет загрузчик YouTube.")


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
