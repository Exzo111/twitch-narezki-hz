"""Монтаж вертикального ролика: стример сверху, залипалка снизу, субтитры по одному слову на стыке."""
import glob
import os
import random
import re
import subprocess
import threading

import cv2
import numpy as np

import faces
import generators
import swears
from util import BACKGROUNDS, FONTS, NO_WINDOW, WORK, ffmpeg_bin, log, probe_duration, probe_size, run, video_encoder_args

OUT_W, OUT_H = 1080, 1920
VIDEO_EXT = (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v")


# ---------- кадр сверху ----------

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


def _ass_col(hex_rgb, alpha=0):
    c = (str(hex_rgb or "FFFFFF").lstrip("#") + "FFFFFF")[:6]
    return f"&H{alpha:02X}{c[4:6]}{c[2:4]}{c[0:2]}"


def _chunks(ws, n):
    """Группы по n слов: новая группа и после паузы, и после конца фразы."""
    groups, cur = [], []
    for i, w in enumerate(ws):
        if cur and (len(cur) >= n or w["start"] - cur[-1]["end"] > 0.6
                    or re.search(r"[.!?…]$", cur[-1]["text"].strip())):
            groups.append(cur)
            cur = []
        cur.append(w)
    if cur:
        groups.append(cur)
    return groups


def write_ass(path, words, clip_start, clip_end, cfg, y, extra=None):
    col = cfg.get("subtitle_color", "FFFFFF")
    hl = cfg.get("subtitle_highlight", "FFE14D")
    size = int(cfg.get("subtitle_size", 92))
    n = max(1, min(3, int(cfg.get("subtitle_words", 1))))
    outline = max(0, min(16, int(cfg.get("subtitle_outline", 8))))
    chat_size = int(cfg.get("chat_size", 40))
    chat_bg = int(255 * (1 - max(0, min(100, int(cfg.get("chat_bg", 55)))) / 100))
    font = cfg.get("subtitle_font", "Arial Black")
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {OUT_W}
PlayResY: {OUT_H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: W,{font},{size},{_ass_col(col)},&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,{outline},3,5,40,40,0,1
Style: Chat,Arial,{chat_size},&H00FFFFFF,&H000000FF,&H{chat_bg:02X}000000,&H{chat_bg:02X}000000,-1,0,0,0,100,100,0,0,3,{max(4, chat_size // 4)},0,1,40,40,0,1
Style: Badge,{font},46,&H00FFFFFF,&H000000FF,&H00E85C6C,&H00000000,-1,0,0,0,100,100,0,0,3,14,0,7,40,40,0,1
Style: Next,{font},58,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,7,3,5,40,40,0,1
Style: Flash,Arial,10,&H00FFFFFF,&H000000FF,&H00FFFFFF,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    upper = bool(cfg.get("subtitle_uppercase", True))
    ws = []
    for w in words:
        if w["end"] <= clip_start or w["start"] >= clip_end:
            continue
        txt = _clean(w["text"], upper)
        if w.get("mute"):
            txt = swears.mask(txt)
        txt = txt.replace("{", "(").replace("}", ")").replace("\\", "")
        if txt:
            ws.append({**w, "txt": txt, "j": len(ws)})
    hl_tag = "\\c" + _ass_col(hl) + "&"
    base_tag = "\\c" + _ass_col(col) + "&"
    for g in _chunks(ws, n):
        # ширина строки примерно; если не влезает в 1000 px — ужимаем
        est = sum(len(w["txt"]) for w in g) * size * 0.66 + (len(g) - 1) * size * 0.3
        sc = min(100, int(100 * 1000 / est)) if est > 0 else 100
        for i, w in enumerate(g):
            s = w["start"] - clip_start
            nxt = g[i + 1]["start"] - clip_start if i + 1 < len(g) else None
            if nxt is None:
                e = min((w["end"] - clip_start) + 0.5, s + 1.5)
                j = w["j"]
                if j + 1 < len(ws):
                    e = min(e, ws[j + 1]["start"] - clip_start)
            else:
                e = nxt
            e = max(e, s + 0.12)
            if len(g) == 1:
                body = w["txt"]
            else:
                body = " ".join((("{" + hl_tag + "}") + x["txt"] + ("{" + base_tag + "}")) if k == i else x["txt"]
                                for k, x in enumerate(g))
            pop = r"\fscx118\fscy118\t(0,90,\fscx{0}\fscy{0})".format(sc) if i == 0 else rf"\fscx{sc}\fscy{sc}"
            lines.append(f"Dialogue: 0,{_ass_time(s)},{_ass_time(e)},W,,0,0,0,,{{{pop}\\pos(540,{y})}}{body}")
    lines += list(extra or [])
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
        # переделанные анимации: старые готовые файлы этих видов выбрасываем один раз
        mark = os.path.join(ANIM_CACHE, "v4.txt")
        if not os.path.exists(mark):
            for k in ("multiply", "hexagon", "rings", "plinko", "glass", "spiral", "saw"):
                for f in _cached(k):
                    try:
                        os.remove(f)
                    except OSError:
                        pass
            open(mark, "w").close()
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

MIN_SEG = 0.15


def segments(proj):
    """Куски исходника (в секундах от начала файла source), которые остаются в ролике: [start,end] минус вырезы."""
    off = proj["source_offset"]
    a, b = proj["start"] - off, proj["end"] - off
    segs = [(a, b)]
    for ca, cb in sorted(proj.get("cuts") or []):
        ca, cb = ca - off, cb - off
        nxt = []
        for x, y in segs:
            if cb <= x or ca >= y:
                nxt.append((x, y))
                continue
            if ca > x:
                nxt.append((x, ca))
            if cb < y:
                nxt.append((cb, y))
        segs = nxt
    return [(max(0.0, x), y) for x, y in segs if y - x >= MIN_SEG]


def to_output(segs, t):
    """Время в исходнике -> время в готовом ролике (None, если этот момент вырезан)."""
    acc = 0.0
    for x, y in segs:
        if x <= t <= y:
            return acc + (t - x)
        acc += y - x
    return None


def output_words(proj, segs):
    off = proj["source_offset"]
    out = []
    for w in proj.get("words") or []:
        s0 = to_output(segs, w["start"] - off)
        e0 = to_output(segs, w["end"] - off)
        if s0 is None and e0 is None:
            continue
        if s0 is None:
            s0 = max(0.0, e0 - 0.2)
        if e0 is None:
            e0 = s0 + 0.2
        out.append({**w, "start": s0, "end": e0})
    return out


def _value_at(keys, t, i):
    if t <= keys[0][0]:
        return keys[0][i]
    for (t0, *a), (t1, *b) in zip(keys, keys[1:]):
        if t0 <= t <= t1:
            k = (t - t0) / max(t1 - t0, 1e-6)
            return a[i - 1] + (b[i - 1] - a[i - 1]) * k
    return keys[-1][i]


def _keys_for(keys, x, y):
    """Ключи кадра внутри куска [x,y], со временем от начала куска."""
    inner = [(t - x, l, tp) for t, l, tp in keys if x < t < y]
    first = (0.0, _value_at(keys, x, 1), _value_at(keys, x, 2))
    last = (y - x, _value_at(keys, y, 1), _value_at(keys, y, 2))
    return [first] + inner + [last]


def mute_ranges(words_out):
    rng = []
    for w in words_out:
        if w.get("mute"):
            rng.append((max(0.0, w["start"] - 0.06), w["end"] + 0.06))
    return rng


def video_bitrate(cfg, seconds):
    """Битрейт видео, чтобы ролик весил около target_mb (0 = максимальное качество без ограничения)."""
    mb = float(cfg.get("target_mb", 12) or 0)
    if mb <= 0:
        return None
    total_bits = mb * 1024 * 1024 * 8 * 0.94  # небольшой запас на контейнер
    v = total_bits / max(seconds, 1) - 128_000
    return int(min(10_000_000, max(1_800_000, v)))


def _ass_esc(t):
    return str(t).replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def subtitle_y(cfg, top_h):
    pos = cfg.get("subtitle_position", "middle")
    bot_h = OUT_H - top_h
    y = top_h if pos == "middle" else (top_h + bot_h // 2 if pos == "bottom" else top_h // 2)
    return max(80, min(OUT_H - 80, y + int(cfg.get("subtitle_offset", 0))))


def overlay_lines(proj, segs, hook_len, total, top_h, cfg):
    """Чат на экране, метка «Часть N», «продолжение в профиле» и вспышка после хука."""
    out = []
    if hook_len > 0:  # короткая белая вспышка: «а теперь с начала»
        out.append(f"Dialogue: 2,{_ass_time(hook_len - 0.02)},{_ass_time(hook_len + 0.22)},Flash,,0,0,0,,"
                   r"{\an7\pos(0,0)\alpha&H40&\fad(0,200)\p1}m 0 0 l 1080 0 1080 1920 0 1920{\p0}")
    # сообщения чата: позиция, размер, число строк и время — из настроек; отдельные можно скрыть в редакторе
    chat_on = proj.get("chat_on")
    if chat_on is None:
        chat_on = cfg.get("chat_overlay", True)
    if chat_on and proj.get("chat"):
        off = proj["source_offset"]
        size = int(cfg.get("chat_size", 40))
        rows = max(1, min(5, int(cfg.get("chat_rows", 3))))
        stay = float(cfg.get("chat_seconds", 2.6))
        limit = int(cfg.get("chat_max", 14))
        where = cfg.get("chat_pos", "lb")
        hidden = set(proj.get("chat_off") or [])
        step = int(size * 1.75)
        max_chars = max(14, int(880 / (0.55 * size)))
        right = where.endswith("r") or where in ("rb", "rt")
        top = where in ("lt", "rt")
        x = OUT_W - 40 if right else 40
        an = (9 if right else 7) if top else (3 if right else 1)
        y0 = (130 if proj.get("part") else 50) if top else top_h - 60
        sy, half = subtitle_y(cfg, top_h), int(cfg.get("subtitle_size", 92)) * 0.6 + 16
        if not top and sy - half < y0 < sy + half + 200:
            y0 = int(sy - half)  # чат не налезает на субтитры
        if top and y0 - 20 < sy + half and sy - half < y0 + rows * step:
            y0 = int(sy + half + 10)
        shown, slot_end = 0, [0.0] * rows
        colors = ["&H00FF8C8C&", "&H0066D9FF&", "&H00A8FF8C&", "&H00FFB48C&", "&H00F08CFF&"]
        last_t = -9
        for idx, (t, nick, msg) in enumerate(proj["chat"]):
            if idx in hidden:
                continue
            o = to_output(segs, t - off)
            if o is None:
                continue
            o += hook_len
            if o - last_t < 0.45 or shown >= limit or o > total - 0.8:
                continue
            free = [r for r in range(rows) if slot_end[r] <= o]
            if not free:
                continue
            row = free[0]
            last_t = o
            shown += 1
            end = min(total, o + stay)
            slot_end[row] = end
            yy = y0 + row * step if top else y0 - row * step
            col = colors[sum(map(ord, str(nick))) % len(colors)]
            nick_s = _ass_esc(nick)[:16]
            text = _ass_esc(msg)[:max(4, max_chars - len(nick_s) - 2)]
            out.append(f"Dialogue: 1,{_ass_time(o)},{_ass_time(end)},Chat,,0,0,0,,"
                       f"{{\\an{an}\\pos({x},{yy})\\fad(120,250)\\c{col}}}{nick_s}: "
                       f"{{\\c&H00FFFFFF&}}{text}")
    part = proj.get("part")
    if part:
        k, n = part
        out.append(f"Dialogue: 3,{_ass_time(0)},{_ass_time(total)},Badge,,0,0,0,,{{\\an7\\pos(40,40)}}ЧАСТЬ {k}")
        if k < n:
            out.append(f"Dialogue: 3,{_ass_time(max(0, total - 2.8))},{_ass_time(total)},Next,,0,0,0,,"
                       f"{{\\an5\\pos(540,{max(200, top_h // 3)})\\fad(200,0)}}ПРОДОЛЖЕНИЕ — В ПРОФИЛЕ")
    return out


def render_project(proj_dir, cfg, out_path, quality="final"):
    """Собирает ролик из проекта (исходник с запасом + границы + вырезы + слова + фон)."""
    import json
    with open(os.path.join(proj_dir, "project.json"), encoding="utf-8") as f:
        proj = json.load(f)
    src = os.path.join(proj_dir, proj.get("source", "source.mp4"))
    segs = segments(proj)
    if not segs:
        raise RuntimeError("После вырезов ничего не осталось")
    off = proj["source_offset"]
    hook = proj.get("hook") if cfg.get("hook_enabled", True) else None
    hook_seg = (hook[0] - off, hook[1] - off) if hook else None
    hook_len = (hook_seg[1] - hook_seg[0]) if hook_seg else 0.0
    total = sum(y - x for x, y in segs) + hook_len

    top_h = int(cfg.get("top_height", 960))
    top_h -= top_h % 2
    bot_h = OUT_H - top_h
    sw, sh = probe_size(src)
    aspect = OUT_W / top_h
    zoom = max(1.0, float(cfg.get("top_zoom", 1.0)))
    crop_h = sh / zoom
    crop_w = crop_h * aspect
    if crop_w > sw:
        crop_w = sw
        crop_h = sw / aspect
    crop_w, crop_h = int(crop_w) // 2 * 2, int(crop_h) // 2 * 2

    scan_path = os.path.join(proj_dir, "faces.json")
    scan = None
    if os.path.exists(scan_path):
        try:
            with open(scan_path, encoding="utf-8") as f:
                scan = json.load(f)
        except Exception:
            scan = None
    if scan is None:
        scan = faces.scan(src)
        tmp = scan_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(scan, f)
        os.replace(tmp, scan_path)
    keys, _ = faces.camera(scan, crop_w, crop_h, proj.get("words"), proj["source_offset"],
                           speed=int(cfg.get("speaker_speed", 5)), switch=bool(cfg.get("speaker_switch", True)))

    # фон снизу: тот же, что был (с новой длиной), или подобрать
    bg = proj.get("bg") or {}
    if not bg.get("path") or not os.path.exists(bg["path"]):
        path, off, note = pick_background(proj_dir, 0, total, cfg, bot_h)
        bg = {"path": path, "offset": off, "note": note}
    else:
        d = probe_duration(bg["path"])
        if bg.get("offset", 0) + total > d - 0.5:
            bg["offset"] = max(0.0, random.uniform(0, max(0.0, d - total - 1)))
    proj["bg"] = bg
    proj["duration"] = round(total, 2)
    with open(os.path.join(proj_dir, "project.json"), "w", encoding="utf-8") as f:
        json.dump(proj, f, ensure_ascii=False, indent=1)

    words_out = [{**w, "start": w["start"] + hook_len, "end": w["end"] + hook_len} for w in output_words(proj, segs)]
    if hook_seg:  # слова хука — в самом начале ролика
        hw = output_words({**proj, "start": hook[0], "end": hook[1], "cuts": []}, [hook_seg])
        words_out = hw + words_out
    extra = overlay_lines(proj, segs, hook_len, total, top_h, cfg)
    ass = os.path.join(proj_dir, "subs.ass")
    y = subtitle_y(cfg, top_h)
    write_ass(ass, words_out, 0.0, total, cfg, y, extra)

    parts = []
    labels = []
    all_segs = ([hook_seg] if hook_seg else []) + segs
    for i, (x, y2) in enumerate(all_segs):
        kk = _keys_for(keys, x, y2)
        parts.append(
            f"[0:v]trim=start={x:.3f}:end={y2:.3f},setpts=PTS-STARTPTS,"
            f"crop={crop_w}:{crop_h}:'{_piecewise(kk, 1)}':'{_piecewise(kk, 2)}',"
            f"scale={OUT_W}:{top_h}:flags=lanczos,setsar=1,fps=30[v{i}];"
            f"[0:a]atrim=start={x:.3f}:end={y2:.3f},asetpts=PTS-STARTPTS[a{i}];")
        labels.append(f"[v{i}][a{i}]")
    mutes = mute_ranges(words_out) if cfg.get("mute_swears", True) else []
    vol = ""
    if mutes:
        cond = "+".join(f"between(t,{a:.2f},{b:.2f})" for a, b in mutes)
        vol = f"asetnsamples=n=256:p=0,volume=enable='{cond}':volume=0,"  # мелкие кадры звука — тишина ровно по слову
    fonts_rel = os.path.relpath(FONTS, proj_dir).replace("\\", "/")
    graph = (
        "".join(parts) +
        f"{''.join(labels)}concat=n={len(all_segs)}:v=1:a=1[top][acat];"
        f"[1:v]scale={OUT_W}:{bot_h}:force_original_aspect_ratio=increase,crop={OUT_W}:{bot_h},setsar=1,fps=30[bot];"
        f"[top][bot]vstack=2,subtitles={os.path.basename(ass)}:fontsdir={fonts_rel}[v];"
        f"[acat]{vol}loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]"
    )
    graph_file = os.path.join(proj_dir, "graph.txt")
    with open(graph_file, "w", encoding="utf-8") as f:
        f.write(graph)
    tmp_out = out_path + ".part"
    cmd = [ffmpeg_bin(), "-y", "-v", "error", "-i", os.path.abspath(src),
           "-stream_loop", "-1", "-ss", f"{bg.get('offset', 0):.2f}", "-i", os.path.abspath(bg["path"]),
           "-filter_complex_script", os.path.basename(graph_file),
           "-map", "[v]", "-map", "[a]", "-t", f"{total:.3f}",
           *video_encoder_args(quality, video_bitrate(cfg, total)), "-r", "30", "-c:a", "aac", "-b:a", "128k",
           "-movflags", "+faststart", "-f", "mp4", os.path.abspath(tmp_out)]
    try:
        try:
            run(cmd, cwd=proj_dir)
        except RuntimeError as e:
            if "filter_complex_script" not in str(e) and "Unrecognized option" not in str(e):
                raise
            cmd[cmd.index("-filter_complex_script")] = "-/filter_complex"
            run(cmd, cwd=proj_dir)
        os.replace(tmp_out, out_path)
    finally:
        if os.path.exists(tmp_out):
            try:
                os.remove(tmp_out)
            except OSError:
                pass
    return bg.get("note", "")
