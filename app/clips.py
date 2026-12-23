"""Готовые клипы Twitch по ссылкам: скачать обычную широкую версию и привести к виду, который понимают монтаж и редактор."""
import os
import re
import subprocess
import threading

from util import CANCEL, NO_WINDOW, Cancelled, ffmpeg_bin, probe_duration, run, video_encoder_args

LINK = re.compile(r"https?://(?:clips\.twitch\.tv/(?:embed\?\S*?\bclip=)?[\w/-]+|(?:(?:www|m|go)\.)?twitch\.tv/(?:[^/\s]+/)?clip/[\w-]+)\S*", re.I)


class BadClip(Exception):
    """Этот клип не взять, причина понятна — объясняем и идём дальше."""


def is_link(url):
    return bool(LINK.fullmatch(str(url or "")))


def _why(e):
    """Ошибка загрузчика → понятная причина по-русски."""
    m = str(e).lower()
    for keys, text in ((("no longer available", "not exist", "404", "unable to find", "no video formats"), "клип удалён или ссылка с ошибкой"),
                       (("urlopen", "getaddrinfo", "timed out", "timeout", "connect", "resolve", "proxy"), "нет связи с Twitch")):
        if any(k in m for k in keys):
            return text
    return re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "").strip()[:200]


def _kinds(path):
    exe = os.path.join(os.path.dirname(ffmpeg_bin()), "ffprobe" + (".exe" if os.name == "nt" else ""))
    r = subprocess.run([exe if os.path.exists(exe) else "ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name",
                        "-of", "csv=p=0", path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW, timeout=60)
    return {tuple(reversed(x.strip().split(",")[:2])) for x in r.stdout.decode("utf-8", "replace").splitlines() if x.strip()}


def fetch(url, out, work, step=lambda p: None):
    """Скачивает клип в out (mp4). Возвращает {"title", "channel", "duration"}. Не вышло — BadClip с причиной."""
    from source import _Quiet, _ydl
    last = {"p": -1}

    def hook(d):
        if CANCEL.is_set():
            raise Cancelled()
        tot = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
        p = int(d.get("downloaded_bytes", 0) * 100 / tot) if tot else 0
        if d.get("status") == "downloading" and p != last["p"]:
            last["p"] = p
            step(min(1.0, p / 100))
    for f in os.listdir(work):
        if f.startswith("raw."):
            os.remove(os.path.join(work, f))
    box = {}

    def dl():
        try:
            # portrait — вертикальная обрезка самого Twitch, нам нужен весь кадр
            with _ydl({"format": "b[format_id!^=portrait]/b", "outtmpl": os.path.join(work, "raw.%(ext)s"), "progress_hooks": [hook], "logger": _Quiet(),
                       "ffmpeg_location": os.path.dirname(ffmpeg_bin())}) as y:
                box["info"] = y.extract_info(url, download=True)
        except BaseException as e:  # noqa
            box["err"] = e
    t = threading.Thread(target=dl, daemon=True)
    t.start()
    while t.is_alive():  # «Остановить» срабатывает сразу
        t.join(.5)
        if CANCEL.is_set():
            raise Cancelled()
    if "err" in box:
        raise BadClip(_why(box["err"]))
    got = [os.path.join(work, f) for f in os.listdir(work) if f.startswith("raw.") and not f.endswith((".part", ".ytdl"))]
    if not got:
        raise BadClip("видео не скачалось")
    src, info = max(got, key=os.path.getsize), box["info"] or {}
    kinds = _kinds(src)
    try:
        if not any(k == "audio" for k, _ in kinds):
            raise BadClip("в клипе нет звука")
        copy = {("video", "h264"), ("audio", "aac")} <= kinds
        run([ffmpeg_bin(), "-y", "-v", "error", "-i", src, "-map", "0:v:0", "-map", "0:a:0",
             *(["-c", "copy"] if copy else [*video_encoder_args("intermediate"), "-c:a", "aac", "-b:a", "192k"]), "-movflags", "+faststart", "-f", "mp4", out])
    finally:
        os.remove(src)
    dur = probe_duration(out)
    if dur < 2:
        raise BadClip("клип пустой или слишком короткий")
    return {"title": info.get("title") or "клип", "channel": info.get("channel") or "", "duration": dur}
