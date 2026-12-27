"""Откуда берём стрим: запись с Twitch или локальный файл."""
import glob
import json
import os
import re
import subprocess
import threading
import time
from urllib.parse import urljoin

from util import CANCEL, NO_WINDOW, Cancelled, chat_tool, ffmpeg_bin, log, probe_duration, run, video_encoder_args


def _ydl(opts=None):
    import yt_dlp
    base = {"quiet": True, "no_warnings": True, "noprogress": True, "socket_timeout": 30, "retries": 5}
    if opts:
        base.update(opts)
    return yt_dlp.YoutubeDL(base)


class VodUnavailable(Exception):
    """Twitch не отдаёт запись — программа тут ни при чём, просто объясняем."""


def _vod_info(url):
    """Данные записи. Если Twitch знает о записи, но видео не даёт, yt-dlp падает с TypeError — пробуем ещё и объясняем по-человечески."""
    for k in range(3):
        try:
            with _ydl({"logger": _Quiet()}) as ydl:
                return ydl.extract_info(url, download=False)
        except TypeError:
            pass
        except Exception as e:
            if "does not exist" in str(e):
                raise VodUnavailable("Такой записи на Twitch нет: её удалили или ссылка с ошибкой.")
            if "subscriber-only" in str(e):
                break
            raise
        if k < 2:
            log("Twitch не отдал видео, пробую ещё раз…")
            if CANCEL.wait(3):
                raise Cancelled()
    raise VodUnavailable(f"Twitch пока не отдаёт эту запись: {url}\nТак бывает, если она временно закрыта или доступна только по подписке. "
                         "Попробуй позже или вставь ссылку на другой стрим.")


class _Quiet:
    """yt-dlp не пишет свои ошибки на английском в лог — мы объясняем сами."""
    def debug(self, m): pass
    info = warning = error = debug


def latest_vod_url(channel):
    """Ссылка на последнюю запись стрима канала."""
    url = f"https://www.twitch.tv/{channel}/videos?filter=archives&sort=time"
    with _ydl({"extract_flat": "in_playlist", "playlistend": 3}) as ydl:
        info = ydl.extract_info(url, download=False)
    entries = [e for e in (info.get("entries") or []) if e]
    if not entries:
        return None
    e = entries[0]
    vid = str(e.get("id") or "").lstrip("v")
    return e.get("url") or f"https://www.twitch.tv/videos/{vid}"


def is_live(channel):
    try:
        with _ydl() as ydl:
            info = ydl.extract_info(f"https://www.twitch.tv/{channel}", download=False)
        return bool(info.get("is_live"))
    except Exception as e:
        if re.search(r"not currently live|offline|does not exist", str(e), re.I):
            return False
        raise  # нет связи — это не «стрим закончился»


def vod_id_from(url_or_id):
    m = re.search(r"(\d{6,})", str(url_or_id))
    return m.group(1) if m else None


def parse_chat(path):
    """Чат из JSON TwitchDownloader -> список (секунда, ник, текст)."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    out = []
    for c in data.get("comments", []):
        t = c.get("content_offset_seconds")
        msg = (c.get("message") or {}).get("body") or ""
        nick = ((c.get("commenter") or {}).get("display_name")) or ""
        if t is not None and msg:
            out.append((float(t), nick, msg))
    out.sort(key=lambda x: x[0])
    return out


COPY_FROM = 13.0  # ближе к началу файла копирование без пережатия может сдвинуть время — там режем с пережатием


def cut_piece(src, start, dur, out_path):
    """Кусок [start, start+dur]. Если можно — просто копия без пережатия (в десятки раз быстрее и без потери качества):
    в начале файла остаются лишние кадры до нужной секунды, но они помечены «не показывать»."""
    # связь с Twitch оборвалась — не ждём вечно
    net = ["-rw_timeout", "30000000"] if re.match(r"https?://", str(src)) else []
    if start >= COPY_FROM:
        try:
            run([ffmpeg_bin(), "-y", "-v", "error", *net, "-ss", f"{start:.3f}", "-i", src, "-t", f"{dur:.3f}",
                 "-map", "0:v:0", "-map", "0:a:0", "-c", "copy", "-movflags", "+faststart", "-f", "mp4", out_path], grow=out_path)
            if _good_copy(out_path, dur):
                return
        except Cancelled:
            raise
        except Exception:
            pass  # не вышло — ниже обычный способ
    run([ffmpeg_bin(), "-y", "-v", "error", *net, "-ss", f"{start:.3f}", "-i", src,
         "-t", f"{dur:.3f}", *video_encoder_args("intermediate"), "-r", "30",
         "-c:a", "aac", "-b:a", "192k", "-f", "mp4", out_path], grow=out_path)


def _good_copy(path, dur):
    """Копия годится, если видео H.264 (его понимают и редактор, и монтаж), начинается сразу и нужной длины."""
    exe = os.path.join(os.path.dirname(ffmpeg_bin()), "ffprobe" + (".exe" if os.name == "nt" else ""))
    r = subprocess.run([exe if os.path.exists(exe) else "ffprobe", "-v", "error", "-show_entries",
                        "stream=codec_type,codec_name,start_time,duration", "-of", "json", path],
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW, timeout=60)
    st = {q["codec_type"]: q for q in json.loads(r.stdout or b"{}").get("streams", [])}
    v, a = st.get("video"), st.get("audio")
    if not v or not a or v["codec_name"] != "h264" or a["codec_name"] != "aac":
        return False
    return all(abs(float(q.get("start_time") or 0)) < .12 and abs(float(q.get("duration") or 0) - dur) < 1.0 for q in (v, a))


def _playlist(url):
    """Сегменты записи: ([(начало, длина, адрес)], адрес общего заголовка или None)."""
    if re.match(r"https?://", url):
        import requests
        r = requests.get(url, timeout=30)
        r.raise_for_status()
        text = r.text
    else:
        with open(url, encoding="utf-8") as f:
            text = f.read()
    segs, t, d, init = [], 0.0, None, None
    for ln in text.splitlines():
        ln = ln.strip()
        if ln.startswith("#EXTINF:"):
            d = float(ln[8:].split(",")[0])
        elif ln.startswith("#EXT-X-MAP:"):
            m = re.search(r'URI="([^"]+)"', ln)
            init = urljoin(url, m.group(1)) if m else None
        elif ln and not ln.startswith("#") and d is not None:
            segs.append((t, d, urljoin(url, ln)))
            t += d
            d = None
    return segs, init


def _fetch(url, out):
    if not re.match(r"https?://", url):
        with open(url, "rb") as f:
            out.write(f.read())
        return
    import requests
    for k in range(4):
        if CANCEL.is_set():
            raise Cancelled()
        r = requests.get(url, timeout=60)
        if r.status_code == 403 and "-unmuted" in url:  # кусок с отключённым звуком лежит под другим именем
            url = url.replace("-unmuted", "-muted")
            continue
        if r.ok:
            out.write(r.content)
            return
        time.sleep(2)
    raise RuntimeError(f"сегмент записи не скачался (код {r.status_code})")


def cut_segments(src, start, dur, out_path):
    """Как cut_piece, но без перемотки: берём сегменты записи прямо из списка. Медленнее, зато не сбивается,
    если у стрима были обрывы и метки времени внутри записи прыгают."""
    segs, init = _playlist(src)
    use = [q for q in segs if q[0] + q[1] > start - 24 and q[0] < start + dur + 12]
    if not use:
        raise RuntimeError("в записи нет такого места")
    raw, whole = out_path + ".seg", out_path + ".whole.mp4"
    try:
        with open(raw, "wb") as f:
            if init:
                _fetch(init, f)
            for q in use:
                _fetch(q[2], f)
        run([ffmpeg_bin(), "-y", "-v", "error", "-i", raw, "-map", "0:v:0", "-map", "0:a:0", "-c", "copy", "-f", "mp4", whole])
        cut_piece(whole, max(0.0, start - use[0][0]), dur, out_path)
    finally:
        for p in (raw, whole):
            try:
                os.remove(p)
            except OSError:
                pass


class TwitchSource:
    def __init__(self, url, cfg, work):
        self.url = url if url.startswith("http") else f"https://www.twitch.tv/videos/{url}"
        self.vod_id = vod_id_from(self.url)
        self.cfg = cfg
        self.work = work
        log("Получаю информацию о записи стрима…")
        info = _vod_info(self.url)
        self.title = info.get("title") or ""
        self.duration = float(info.get("duration") or 0)
        self.date = (info.get("upload_date") or "")
        self.vod_start = info.get("timestamp")
        self.channel = (info.get("uploader_id") or info.get("uploader") or cfg.get("channel") or "").lower()
        fmts = info.get("formats") or []
        maxq = int(cfg.get("max_quality", 1080))
        vids = [f for f in fmts if f.get("vcodec") not in (None, "none") and (f.get("height") or 0) <= maxq]
        vids.sort(key=lambda f: ((f.get("height") or 0), (f.get("fps") or 0), (f.get("tbr") or 0)))
        if not vids:
            raise RuntimeError("Не нашёл видеопоток у записи.")
        self.video_url = vids[-1]["url"]
        # полегче, чтобы посмотреть на лицо стримера: 480p или ближайшее, что есть
        self.look_url = min(vids, key=lambda f: (abs((f.get("height") or 0) - 480), f.get("fps") or 0))["url"]
        log(f"Запись: «{self.title}», {self.duration/3600:.1f} ч, качество {vids[-1].get('height')}p")
        auds = [f for f in fmts if f.get("vcodec") in (None, "none") and f.get("acodec") not in (None, "none")]
        self.audio_format = auds[-1]["format_id"] if auds else None
        self.lowest_format = vids[0]["format_id"]

    def name(self):
        return f"{self.cfg['channel']}_{self.date or 'stream'}_{self.vod_id}"

    def freshen(self, wav_path, chat_path):
        """Прошлый раз эту запись начали резать, пока стрим ещё шёл, — тот звук и чат неполные, скачаем заново."""
        import wave
        try:
            with wave.open(wav_path, "rb") as w:
                if not self.duration or w.getnframes() / w.getframerate() > self.duration - 60:
                    return
        except FileNotFoundError:
            return
        except (OSError, EOFError, wave.Error):
            pass
        for p in (wav_path, wav_path + ".ok3", chat_path):
            try:
                os.remove(p)
            except OSError:
                pass

    def get_audio(self, wav_path):
        mark = wav_path + ".ok3"  # звук, скачанный старыми версиями, мог «съехать» по времени — качаем заново
        if os.path.exists(wav_path) and os.path.exists(mark):
            return
        for old in (wav_path, mark):
            try:
                os.remove(old)
            except OSError:
                pass
        log("Скачиваю звук стрима (только звук, это быстрее видео)…")
        fmt = self.audio_format or self.lowest_format
        tmpl = os.path.join(self.work, "audio_src.%(ext)s")
        from util import progress
        last = {"p": -1}

        def hook(d):
            if CANCEL.is_set():
                raise Cancelled()
            if d.get("status") == "downloading":
                tot = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                frag = (d.get("fragment_index"), d.get("fragment_count"))
                pct = (d.get("downloaded_bytes", 0) / tot) if tot else ((frag[0] or 0) / (frag[1] or 1) if frag[1] else 0)
                p = int(pct * 100)
                if p != last["p"]:
                    last["p"] = p
                    progress(0.02 + 0.12 * pct, "audio", f"Скачиваю звук стрима: {p}%")
        box = {}

        def dl():
            try:
                # пропущенный кусок сдвинул бы весь звук после него — субтитры были бы «из другого места»
                with _ydl({"format": fmt, "outtmpl": tmpl, "concurrent_fragment_downloads": 8, "progress_hooks": [hook],
                           "skip_unavailable_fragments": False, "fragment_retries": 30, "retries": 10,
                           "ffmpeg_location": os.path.dirname(ffmpeg_bin())}) as ydl:
                    ydl.download([self.url])
            except BaseException as e:  # noqa
                box["err"] = e

        t = threading.Thread(target=dl, daemon=True)
        t.start()
        while t.is_alive():  # «Остановить» срабатывает сразу, даже если yt-dlp сейчас ждёт сеть
            t.join(0.5)
            if CANCEL.is_set():
                raise Cancelled()
        if "err" in box:
            if CANCEL.is_set():
                raise Cancelled()
            raise box["err"]
        src = [p for p in glob.glob(os.path.join(glob.escape(self.work), "audio_src.*")) if not re.search(r"\.(part|ytdl|temp\.)", os.path.basename(p))][0]
        log("Готовлю звук для анализа…")
        # aresample=async: дыры во времени (переподключения стрима) заполняются тишиной,
        # чтобы секунда звука совпадала с той же секундой видео
        def make(af, out):
            run([ffmpeg_bin(), "-y", "-v", "error", "-i", src, "-vn", "-af", af,
                 "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-map_metadata", "-1", "-fflags", "+bitexact", out])
            with wave.open(out, "rb") as w:
                return w.getnframes() / w.getframerate()

        import wave
        got = make("aresample=async=1:first_pts=0", wav_path)
        try:
            if self.duration and abs(got - self.duration) > 5:
                # у записи прыгают метки времени — «дыр» на самом деле нет. Склеиваем звук подряд и берём то, что ближе к длине стрима:
                # по этой же длине идут чат и видео, иначе моменты уезжают на минуты
                other = wav_path + ".2.wav"
                got2 = make("asetpts=N/SR/TB", other)
                if abs(got2 - self.duration) < abs(got - self.duration):
                    os.replace(other, wav_path)
                    got = got2
                else:
                    os.remove(other)
            if self.duration and abs(got - self.duration) > 5:
                log(f"⚠ Длина звука ({got / 60:.1f} мин) не совпадает с длиной стрима ({self.duration / 60:.1f} мин) — "
                    "субтитры могут сдвинуться. Пришли эту строку создателю программы.")
        except Exception:
            pass
        open(mark, "w").close()
        try:
            os.remove(src)
        except OSError:
            pass

    def get_chat(self, json_path):
        if os.path.exists(json_path):
            try:
                return parse_chat(json_path)
            except ValueError:  # прошлая загрузка оборвалась на середине
                os.remove(json_path)
        tool = chat_tool()
        if not tool:
            log("TwitchDownloaderCLI не найден — ищу моменты только по звуку.")
            return []
        log("Скачиваю чат стрима…")
        try:
            # -E: вшить картинки смайликов Twitch и сторонних (7TV, BTTV, FFZ) — их покажем в чате на экране
            # run слушает «Остановить» и не ждёт вечно, если Twitch замолчал
            try:
                run([tool, "chatdownload", "--id", self.vod_id, "-o", json_path, "-E",
                     "--bttv", "true", "--ffz", "true", "--stv", "true"], limit=1500)
            except RuntimeError as e:  # старая версия без этих флагов — просто чат
                if "не дождался" in str(e):
                    raise
                if os.path.exists(json_path):  # недописанный: программа спросила бы, заменить ли его, и ждала ответа
                    os.remove(json_path)
                run([tool, "chatdownload", "--id", self.vod_id, "-o", json_path], limit=1500)
            chat = parse_chat(json_path)
            log(f"Сообщений в чате: {len(chat)}")
            return chat
        except Cancelled:
            raise
        except Exception as e:
            log(f"Не получилось скачать чат ({e}) — ищу моменты только по звуку.")
            return []

    def cut(self, start, dur, out_path):
        """Точный кусок видео [start, start+dur]."""
        cut_piece(self.video_url, start, dur, out_path)

    def cut_safe(self, start, dur, out_path):
        cut_segments(self.video_url, start, dur, out_path)


class LocalSource:
    """Стрим, который уже скачан на компьютер (+ необязательный файл чата)."""

    def __init__(self, video_path, chat_path, cfg, work):
        self.video_path = self.look_url = video_path
        self.chat_path = chat_path
        self.cfg = cfg
        self.work = work
        self.duration = probe_duration(video_path)
        self.title = os.path.splitext(os.path.basename(video_path))[0]
        log(f"Файл: {self.title}, {self.duration/3600:.2f} ч")

    def name(self):
        st = os.stat(self.video_path)  # у разных файлов бывает одно имя — звук прошлого не должен достаться новому
        return re.sub(r"[^\w\-]+", "_", self.title)[:60] + f"_{(st.st_size + int(st.st_mtime)) % 1000000}"

    def get_audio(self, wav_path):
        if os.path.exists(wav_path):
            return
        log("Достаю звук из видео…")
        run([ffmpeg_bin(), "-y", "-v", "error", "-i", self.video_path, "-vn", "-af", "aresample=async=1:first_pts=0",
             "-ac", "1", "-ar", "16000",
             "-c:a", "pcm_s16le", "-map_metadata", "-1", "-fflags", "+bitexact", wav_path])

    def get_chat(self, json_path):
        if self.chat_path and os.path.exists(self.chat_path):
            chat = parse_chat(self.chat_path)
            log(f"Сообщений в чате: {len(chat)}")
            return chat
        log("Файла чата нет — ищу моменты только по звуку.")
        return []

    def cut(self, start, dur, out_path):
        cut_piece(self.video_path, start, dur, out_path)

    def cut_safe(self, start, dur, out_path):
        (cut_segments if self.video_path.endswith(".m3u8") else cut_piece)(self.video_path, start, dur, out_path)
