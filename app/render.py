"""Монтаж вертикального ролика: стример сверху, залипалка снизу, субтитры по одному слову на стыке."""
import glob
import os
import random
import re
import subprocess
import threading

import cv2
import numpy as np

import generators
from util import BACKGROUNDS, FONTS, NO_WINDOW, WORK, ffmpeg_bin, log, probe_duration, probe_size, run, video_encoder_args

OUT_W, OUT_H = 1080, 1920
VIDEO_EXT = (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v")


# ---------- слежение за лицом ----------

def face_track(path, step=1 / 3):
    """Центр лица по времени: список (t, x, y) в пикселях исходника (None, если лица нет).
    Кадры (3 в секунду, уменьшенные, серые) достаёт ffmpeg — это намного быстрее, чем читать всё видео в Python."""
    det = cv2.CascadeClassifier(os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml"))
    prof = cv2.CascadeClassifier(os.path.join(cv2.data.haarcascades, "haarcascade_profileface.xml"))
    if det.empty():
        log("Нет файлов распознавания лиц OpenCV — кадр будет по центру")
        return []
    sw, sh = probe_size(path)
    W = 480
    H = int(round(sh * W / sw / 2)) * 2
    k = W / sw
    fps = 1 / step
    proc = subprocess.run([ffmpeg_bin(), "-v", "error", "-i", path, "-vf", f"fps={fps},scale={W}:{H}",
                           "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
    buf = proc.stdout
    n = len(buf) // (W * H)
    res = []
    last = None
    for i in range(n):
        small = np.frombuffer(buf, np.uint8, W * H, i * W * H).reshape(H, W)
        small = cv2.equalizeHist(small)
        faces = list(det.detectMultiScale(small, 1.15, 5, minSize=(28, 28)))
        if not faces and not prof.empty():
            faces = list(prof.detectMultiScale(small, 1.15, 5, minSize=(28, 28)))
        t = i / fps
        if faces:
            if last is not None:
                faces.sort(key=lambda f: (abs((f[0] + f[2] / 2) / k - last) > sw * 0.25, -f[2] * f[3]))
            else:
                faces.sort(key=lambda f: -f[2] * f[3])
            fx, fy, fw, fh = faces[0]
            cx, cy = (fx + fw / 2) / k, (fy + fh / 2) / k
            last = cx
            res.append((t, cx, cy))
        else:
            res.append((t, None, None))
    return res


def _camera_path(track, src_w, src_h, crop_w, crop_h):
    """Плавная «операторская» траектория кадра по лицу. Возвращает ключевые точки (t, x, y) левого верхнего угла."""
    if not track:
        return [(0.0, (src_w - crop_w) / 2, (src_h - crop_h) / 2)]
    ts = np.array([t for t, _, _ in track])
    xs = np.array([np.nan if x is None else x for _, x, _ in track], float)
    ys = np.array([np.nan if y is None else y for _, _, y in track], float)
    ok = ~np.isnan(xs)
    if ok.sum() == 0:
        xs[:] = src_w / 2
        ys[:] = src_h / 2
    else:
        xs = np.interp(ts, ts[ok], xs[ok])
        ys = np.interp(ts, ts[ok], ys[ok])
    # медианный фильтр от дёрганья
    def med(a, k=7):
        pad = np.pad(a, k // 2, mode="edge")
        return np.array([np.median(pad[i:i + k]) for i in range(len(a))])
    xs, ys = med(xs), med(ys)
    # камера двигается, только когда лицо ушло от центра (мёртвая зона), и плавно
    camx, camy = xs[0], ys[0]
    outx, outy = [], []
    dz = crop_w * 0.12
    for x, y in zip(xs, ys):
        if abs(x - camx) > dz:
            camx += (x - camx - np.sign(x - camx) * dz) * 0.35
        camy += (y - camy) * 0.2
        outx.append(camx)
        outy.append(camy)
    keys = []
    for t, x, y in zip(ts, outx, outy):
        left = min(max(x - crop_w / 2, 0), src_w - crop_w)
        top = min(max(y - crop_h * 0.42, 0), src_h - crop_h)  # лицо чуть выше центра
        keys.append((t, left, top))
    # прореживаем до точки в секунду
    thin = [keys[0]]
    for k in keys[1:]:
        if k[0] - thin[-1][0] >= 1.0:
            thin.append(k)
    if thin[-1] is not keys[-1]:
        thin.append(keys[-1])
    return thin


def _piecewise(keys, i):
    """Выражение ffmpeg для линейной интерполяции координаты i по ключам."""
    if len(keys) == 1:
        return f"{keys[0][i]:.1f}"
    terms = []
    for (t0, *a), (t1, *b) in zip(keys, keys[1:]):
        v0, v1 = a[i - 1], b[i - 1]
        terms.append(f"gte(t,{t0:.2f})*lt(t,{t1:.2f})*({v0:.1f}+({v1 - v0:.1f})*(t-{t0:.2f})/{max(t1 - t0, 0.01):.2f})")
    terms.append(f"gte(t,{keys[-1][0]:.2f})*{keys[-1][i]:.1f}")
    return "+".join(terms)


# ---------- субтитры ----------

def _ass_time(t):
    t = max(0.0, t)
    h = int(t // 3600)
    m = int(t % 3600 // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _clean(word, upper):
    w = re.sub(r"^[\"«„(\[\-–—]+|[\"»“)\],.;:…\-–—]+$", "", word.strip())
    return w.upper() if upper else w


def write_ass(path, words, clip_start, clip_end, cfg, y):
    col = cfg.get("subtitle_color", "FFFFFF").lstrip("#")
    col_ass = f"&H00{col[4:6]}{col[2:4]}{col[0:2]}"
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {OUT_W}
PlayResY: {OUT_H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: W,{cfg.get('subtitle_font', 'Arial Black')},{cfg.get('subtitle_size', 92)},{col_ass},&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,8,3,5,40,40,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    ws = [w for w in words if w["end"] > clip_start and w["start"] < clip_end]
    upper = bool(cfg.get("subtitle_uppercase", True))
    for i, w in enumerate(ws):
        txt = _clean(w["text"], upper)
        if not txt:
            continue
        s = w["start"] - clip_start
        nxt = ws[i + 1]["start"] - clip_start if i + 1 < len(ws) else s + 1.0
        e = min(nxt, (w["end"] - clip_start) + 0.5, s + 1.5)
        e = max(e, s + 0.12)
        txt = txt.replace("{", "(").replace("}", ")")
        anim = r"{\fscx118\fscy118\t(0,90,\fscx100\fscy100)" + rf"\pos(540,{y})}}"
        lines.append(f"Dialogue: 0,{_ass_time(s)},{_ass_time(e)},W,,0,0,0,,{anim}{txt}")
    with open(path, "w", encoding="utf-8") as f:
        f.write(head + "\n".join(lines) + "\n")


# ---------- нижняя половина ----------

def folder_backgrounds():
    files = []
    for ext in VIDEO_EXT:
        files += glob.glob(os.path.join(BACKGROUNDS, "**", "*" + ext), recursive=True)
        files += glob.glob(os.path.join(BACKGROUNDS, "**", "*" + ext.upper()), recursive=True)
    return sorted(set(files))


ANIM_CACHE = os.path.join(WORK, "anim_cache")
ANIM_LEN = 80       # секунд в одном готовом файле анимации
ANIM_KEEP = 3        # сколько файлов каждого вида держать
_anim_lock = threading.Lock()


def _cached(kind):
    return sorted(glob.glob(os.path.join(ANIM_CACHE, f"{kind}_*.mp4")))


def prefill_animations(cfg):
    """Заранее рисует анимации (один раз), потом они берутся из кэша мгновенно.
    Каждый запуск добавляет одну свежую, чтобы ролики не повторялись."""
    if cfg.get("background") == "folder" and folder_backgrounds():
        return
    with _anim_lock:
        os.makedirs(ANIM_CACHE, exist_ok=True)
        kinds = [k for k in (cfg.get("animations") or []) if k in generators.GENERATORS]
        for k in kinds:
            files = _cached(k)
            need = 1 if len(files) < ANIM_KEEP else 0
            for _ in range(need):
                seed = random.randrange(1 << 30)
                tmp = os.path.join(ANIM_CACHE, f"_{k}_{seed}.mp4")
                try:
                    generators.make(tmp, ANIM_LEN, OUT_W, 960, seed, k)
                    os.replace(tmp, os.path.join(ANIM_CACHE, f"{k}_{seed}.mp4"))
                except Exception as e:
                    log(f"Анимация {k} не нарисовалась: {e}")
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                    break
            files = _cached(k)
            for old in sorted(files, key=os.path.getmtime)[:-ANIM_KEEP]:
                try:
                    os.remove(old)
                except OSError:
                    pass


def pick_background(work, idx, dur, cfg, H):
    """Путь к видео для низа и смещение начала."""
    mode = cfg.get("background", "mix")
    files = folder_backgrounds()
    if not cfg.get("animations"):
        mode = "folder" if files else mode
    use_folder = files and (mode == "folder" or (mode == "mix" and random.random() < 0.5))
    if use_folder:
        f = random.choice(files)
        d = probe_duration(f)
        off = random.uniform(0, max(0.0, d - dur - 1)) if d > dur + 2 else 0.0
        return f, off, "фон: " + os.path.basename(f)
    kinds = [k for k in (cfg.get("animations") or list(generators.GENERATORS)) if k in generators.GENERATORS]
    ready = [(k, f) for k in kinds for f in _cached(k)]
    if not ready:
        with _anim_lock:  # анимации ещё рисуются заранее — дождёмся, это быстрее, чем рисовать каждую заново
            ready = [(k, f) for k in kinds for f in _cached(k)]
    if ready:
        k, f = random.choice(ready)
        off = random.uniform(0, max(0.0, ANIM_LEN - dur - 1))
        return f, off, "анимация: " + k
    path = os.path.join(work, f"anim_{idx:02d}.mp4")
    kind = generators.make(path, dur + 0.5, OUT_W, H, seed=random.randrange(1 << 30), allowed=kinds)
    return path, 0.0, "анимация: " + kind


# ---------- сборка ----------

def render_clip(src_clip, words, clip_start, out_path, work, idx, cfg):
    dur = probe_duration(src_clip)
    top_h = int(cfg.get("top_height", 960))
    top_h -= top_h % 2
    bot_h = OUT_H - top_h
    sw, sh = probe_size(src_clip)

    # кадр сверху: по лицу
    aspect = OUT_W / top_h
    zoom = max(1.0, float(cfg.get("top_zoom", 1.0)))
    crop_h = sh / zoom
    crop_w = crop_h * aspect
    if crop_w > sw:
        crop_w = sw
        crop_h = sw / aspect
    crop_w, crop_h = int(crop_w) // 2 * 2, int(crop_h) // 2 * 2
    keys = _camera_path(face_track(src_clip), sw, sh, crop_w, crop_h)
    xexpr, yexpr = _piecewise(keys, 1), _piecewise(keys, 2)

    bg_path, bg_off, bg_note = pick_background(work, idx, dur, cfg, bot_h)

    ass = os.path.join(work, f"subs_{idx:02d}.ass")
    pos = cfg.get("subtitle_position", "middle")
    y = top_h if pos == "middle" else (top_h + bot_h // 2 if pos == "bottom" else top_h // 2)
    write_ass(ass, words, clip_start, clip_start + dur, cfg, y)

    fonts_rel = os.path.relpath(FONTS, work).replace("\\", "/")
    graph = (
        f"[0:v]crop={crop_w}:{crop_h}:'{xexpr}':'{yexpr}',scale={OUT_W}:{top_h}:flags=lanczos,setsar=1,fps=30[top];"
        f"[1:v]scale={OUT_W}:{bot_h}:force_original_aspect_ratio=increase,crop={OUT_W}:{bot_h},setsar=1,fps=30[bot];"
        f"[top][bot]vstack=2,subtitles={os.path.basename(ass)}:fontsdir={fonts_rel}[v];"
        f"[0:a]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]"
    )
    graph_file = os.path.join(work, f"graph_{idx:02d}.txt")
    with open(graph_file, "w", encoding="utf-8") as f:
        f.write(graph)
    cmd = [ffmpeg_bin(), "-y", "-v", "error", "-i", os.path.abspath(src_clip),
           "-stream_loop", "-1", "-ss", f"{bg_off:.2f}", "-i", os.path.abspath(bg_path),
           "-filter_complex_script", os.path.basename(graph_file),
           "-map", "[v]", "-map", "[a]", "-t", f"{dur:.3f}",
           *video_encoder_args("final"), "-r", "30", "-c:a", "aac", "-b:a", "192k",
           "-movflags", "+faststart", os.path.abspath(out_path)]
    try:
        run(cmd, cwd=work)
    except RuntimeError as e:
        if "filter_complex_script" not in str(e) and "Unrecognized option" not in str(e):
            raise
        i = cmd.index("-filter_complex_script")
        cmd[i] = "-/filter_complex"  # новые версии ffmpeg
        run(cmd, cwd=work)
    return bg_note
