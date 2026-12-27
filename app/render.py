"""Монтаж вертикального ролика: стример сверху, залипалка снизу, субтитры по одному слову на стыке."""
import glob
import json
import os
import random
import re
import subprocess
import threading
import time

import cv2
import numpy as np

import emotes
import faces
import link
import note as caption  # «note» в этом файле занято подписью к фону
import scene
import swears
from util import BACKGROUNDS, FONTS, STREAMER_BG, NO_WINDOW, WORK, ffmpeg_bin, ffprobe_bin, log, probe_duration, probe_size, read_json, run, video_encoder_args, write_json

OUT_W, OUT_H = 1080, 1920
# настройки, от которых зависит вид ролика: у каждого ролика своя копия (project.json → cfg), в редакторе их можно менять
MONTAGE = ["top_height", "top_zoom", "target_mb", "clarity", "zoom_moments", "smooth", "glow", "game_layout", "speaker_switch", "speaker_speed",
           "subtitle_size", "subtitle_words", "subtitle_position", "subtitle_offset", "subtitle_outline", "subtitle_color", "subtitle_highlight",
           "subtitle_uppercase", "chat_overlay", "chat_pos", "chat_size", "chat_rows", "chat_seconds", "chat_bg", "chat_max", "mute_swears", "max_pause",
           "link_on", "link_text", "link_icon", "link_style", "link_color", "link_outline", "link_outline_color", "link_text_fade", "link_icon_fade", "link_pos", "link_size", "link_x", "link_y",
           "note_on", "note_text", "note_font", "note_size", "note_color", "note_style", "note_outline", "note_outline_color", "note_plate_color", "note_fade", "note_upper", "note_align", "note_angle", "note_pos", "note_x", "note_y", "note_when", "note_secs"]
VIDEO_EXT = (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v")


# ---------- кадр сверху ----------

def _piecewise(keys, i):
    """Выражение ffmpeg для линейной интерполяции координаты i по ключам.
    Деревом, а не длинной суммой: новые ffmpeg не принимают выражения глубже 100 — ролики от минуты не собирались."""
    if len(keys) == 1:
        return f"{keys[0][i]:.1f}"
    parts = []
    for (t0, *a), (t1, *b) in zip(keys, keys[1:]):
        v0, v1 = a[i - 1], b[i - 1]
        parts.append((t1, f"{v0:.1f}+({v1 - v0:.1f})*(t-{t0:.2f})/{max(t1 - t0, 0.01):.2f}" if abs(v1 - v0) >= .05 else f"{v0:.1f}"))
    parts.append((None, f"{keys[-1][i]:.1f}"))

    def tree(q):
        if len(q) == 1:
            return q[0][1]
        m = len(q) // 2
        return f"if(lt(t,{q[m - 1][0]:.2f}),{tree(q[:m])},{tree(q[m:])})"
    return tree(parts)


def _any(conds):
    """Сумма условий для ffmpeg, тоже деревом (вырезов и мата в длинном ролике бывает много)."""
    if len(conds) < 3:
        return "+".join(conds)
    m = len(conds) // 2
    return f"({_any(conds[:m])})+({_any(conds[m:])})"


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
    # Whisper иногда ставит несколько слов в одну и ту же долю секунды — разводим, чтобы они не рисовались друг на друге
    for a, b in zip(ws, ws[1:]):
        if b["start"] < a["start"] + .12:
            b["start"] = a["start"] + .12
            b["end"] = max(b["end"], b["start"] + .05)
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
            e = max(e, s + 0.1)
            if len(g) == 1:
                body = w["txt"]
            else:
                body = " ".join((("{" + hl_tag + "}") + x["txt"] + ("{" + base_tag + "}")) if k == i else x["txt"]
                                for k, x in enumerate(g))
            big = max(sc, min(int(sc * 1.18), int(105000 / est) if est > 0 else 118))  # скачок при появлении не вылезает за экран
            pop = r"\fscx{1}\fscy{1}\t(0,90,\fscx{0}\fscy{0})".format(sc, big) if i == 0 else rf"\fscx{sc}\fscy{sc}"
            lines.append(f"Dialogue: 0,{_ass_time(s)},{_ass_time(e)},W,,0,0,0,,{{{pop}\\pos(540,{y})}}{body}")
    lines += list(extra or [])
    with open(path, "w", encoding="utf-8") as f:
        f.write(head + "\n".join(lines) + "\n")


# ---------- нижняя половина ----------

def folder_backgrounds(only=None):
    """Свои видео для низа. only — папка стримера (у него свои фоны); без неё — общие, без папок стримеров."""
    files = []
    for ext in VIDEO_EXT:
        files += glob.glob(os.path.join(glob.escape(only or BACKGROUNDS), "**", "*" + ext), recursive=True)
        files += glob.glob(os.path.join(glob.escape(only or BACKGROUNDS), "**", "*" + ext.upper()), recursive=True)
    own = os.path.abspath(STREAMER_BG) + os.sep
    return sorted({f for f in files if only or not os.path.abspath(f).startswith(own)})


def cleanup_animations():
    """Анимаций больше нет — удаляем их старые записи, чтобы не занимали место."""
    import shutil
    for d in ("anim_cache", "anim_preview"):
        shutil.rmtree(os.path.join(WORK, d), ignore_errors=True)


def balls_enabled(cfg):
    """Сцены с шариками, отмеченные галочками на вкладке «Фоны»."""
    import balls
    return [k for k in (cfg.get("balls") or []) if k in balls.SCENES]


def pick_background(work, idx, dur, cfg, H, only=None):
    """Видео для низа и смещение начала: наугад из своих видео и отмеченных сцен с шариками.
    Ничего нет — None (низом будет размытый стример). only — конкретная сцена (выбор в редакторе)."""
    files = folder_backgrounds(cfg.get("_bg_dir"))
    f = "balls:" + only if only else random.choice((files + ["balls:" + k for k in balls_enabled(cfg)]) or [None])
    if f and f.startswith("balls:"):
        import balls
        from util import Cancelled
        name = f[6:]
        try:
            path, off = balls.background(name, dur, H, bool(cfg.get("balls_prepare")))
            return path, off, "шарики: " + balls.SCENES[name][1]
        except Cancelled:
            raise
        except Exception as e:
            log(f"Фон с шариками не получился ({str(e)[:150]}) — беру другой")
            f = random.choice(files) if files else None
    if not f:
        return None, 0.0, "без фона"
    d = probe_duration(f)
    off = random.uniform(0, max(0.0, d - dur - 1)) if d > dur + 2 else 0.0
    return f, off, "фон: " + os.path.basename(f)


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


GLIDE = .35  # за сколько секунд кадр переезжает в новое положение, поставленное вручную


def _cached(proj_dir, name, make):
    """Результат make() с запасом в файле проекта: лица и вебку ищем один раз на ролик."""
    path = os.path.join(proj_dir, name)
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    v = make()
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(v, f)
    os.replace(path + ".tmp", path)
    return v


def _box(p, aspect, sw, sh):
    """Рамка, поставленная вручную: {"w": ширина, "keys": [[t, центр x, центр y]]} → (ширина, высота, ключи левого верхнего угла)."""
    w = min(max(64.0, float(p["w"])), sw, sh * aspect)
    w, h = max(2, int(w) // 2 * 2), max(2, min(sh, int(round(w / aspect / 2)) * 2))
    pos = lambda k: (float(min(max(0, k[1] - w / 2), sw - w)), float(min(max(0, k[2] - h / 2), sh - h)))
    ks = sorted(([float(v) for v in k] for k in p["keys"]), key=lambda k: k[0])
    out = [(ks[0][0], *pos(ks[0]))]
    for a, b in zip(ks, ks[1:]):  # стоит на месте, а к следующему положению подъезжает плавно
        t0 = max(a[0] + .01, b[0] - GLIDE)
        out += [(t0, *pos(a)), (max(t0 + .01, b[0]), *pos(b))]
    return w, h, out


def game_default(found, sw, sh, top_h=None):
    """Раскладка «вебка сверху, игра снизу» по найденной вебке (или просто с угла, если не нашли). top_h — высота верха, если она уже задана."""
    if found:
        x, y, w, h = found["cam"]
        d = max(2, round(w * .008))  # рамку вокруг вебки не показываем
        x, y, w, h = x + d, y + d, w - 2 * d, h - 2 * d
        fx, fy = found["face"][:2]
    else:  # вебки нет: сверху весь экран целиком, снизу он же крупно
        x, y, w, h = 0.0, 0.0, float(sw), float(sh)
        fx, fy = sw / 2, sh / 2
    top_h = top_h or int(min(800, max(640, OUT_W / (w / h)))) // 2 * 2
    a = OUT_W / top_h
    cw = min(w, h * a)
    ch = cw / a
    cx = min(max(fx, x + cw / 2), x + w - cw / 2)
    cy = min(max(fy + ch * .06, y + ch / 2), y + h - ch / 2)
    # игра: по центру главного экрана; если вебка немного залезает — отодвигаемся от неё, но прицел держим в кадре
    gx, gy, gw, gh = found["game"] if found else (0, 0, sw, sh)
    b = OUT_W / (OUT_H - top_h)
    bw = min(gw, gh * b)
    bh = bw / b
    mx, my = gx + gw / 2, gy + gh / 2
    if found:
        l, r2, far = mx - bw / 2, mx + bw / 2, sw * .14
        if x + w / 2 < mx and 0 < x + w - l <= far:
            mx += min(x + w - l, max(0, gx + gw - r2))
        elif x + w / 2 > mx and 0 < r2 - x <= far:
            mx -= min(r2 - x, max(0, l - gx))
    rd = lambda v: round(float(v), 1)
    return {"top_h": top_h, "top": {"w": rd(cw), "keys": [[0, rd(cx), rd(cy)]]}, "bot": {"w": rd(bw), "keys": [[0, rd(mx), rd(my)]]}}


def game_start(cfg, found, sw, sh):
    """С чего начать раскладку «вебка и игра»: рамки, запомненные для этого стримера, иначе — найденная вебка."""
    g = cfg.get("game_frame")
    if not g:
        return game_default(found, sw, sh)
    kx, ky = sw / g["sw"], sh / g["sh"]
    part = lambda p: {"w": p["w"] * kx, "keys": [[0, p["keys"][0][1] * kx, p["keys"][0][2] * ky]]}
    return {"top_h": g["top_h"], "top": part(g["top"]), "bot": part(g["bot"])}


def cam_share(proj, found):
    """Какую часть ролика вебка стоит в углу, 0..1 (в остальное время камера на весь экран)."""
    sp = (found or {}).get("spans")
    if sp is None:
        return 1.0
    segs = segments(proj)
    return sum(max(0.0, min(y, d) - max(x, c)) for x, y in segs for c, d in sp) / max(.01, sum(y - x for x, y in segs))


def _face_keys(proj, cfg, scan, found, crop_w, crop_h):
    """Камера за лицом. Пока вебка в углу, лица на экране чужие (люди в видео, игре) — на них не смотрим."""
    how = {"speed": int(cfg.get("speaker_speed", 5)), "switch": bool(cfg.get("speaker_switch", True))}
    off, sp = proj["source_offset"], (found or {}).get("spans")
    if not sp or cam_share(proj, found) >= .97:
        return faces.camera(scan, crop_w, crop_h, proj.get("words"), off, **how)[0]
    fr, end, keys, t = scan["frames"], len(scan["frames"]) * faces.STEP, [], 0.0
    for a, b in [*sp, [end, end]]:
        i, j = int(np.ceil(t / faces.STEP - 1e-6)), int(min(a, end) / faces.STEP)
        if j > i:  # кусок без вебки: своя камера, в стыках стоит на месте
            t0 = i * faces.STEP
            ks = [(k[0] + t0, k[1], k[2]) for k in faces.camera({**scan, "frames": fr[i:j]}, crop_w, crop_h, proj.get("words"), off + t0, **how)[0]]
            ks = [(t, *ks[0][1:])] + [k for k in ks if t < k[0] < a] + [(a, *ks[-1][1:])]
            keys += [k for k in ks if not keys or k[0] > keys[-1][0]]
        t = max(t, b)
    return keys or [(0.0, (scan["w"] - crop_w) / 2, (scan["h"] - crop_h) / 2)]


def mix_boxes(cfg, found, sw, sh, top_h):
    """Рамки вебки и игры для ролика, где раскладка меняется по ходу: высота верха одна на весь ролик, чтобы граница не прыгала."""
    if not cfg.get("game_frame"):
        return game_default(found, sw, sh, top_h)
    g = game_start(cfg, found, sw, sh)
    g["top"]["w"] *= g["top_h"] / top_h  # видно ту же высоту вебки, что человек поставил сам
    return {**g, "top_h": top_h}


def plan(proj, cfg, scan, found):
    """Что и откуда показываем: {"mode": face | hand | game | mix, "top_h", "top": (ширина, высота, ключи), "bot": … или None}.
    mix — стример переключался: пока вебка в углу ("spans"), берём рамки "cam" и "bot", в остальное время — камеру за лицом "top"."""
    fr = proj.get("frame") or {}
    sw, sh = scan["w"], scan["h"]
    mode = fr.get("mode") or "auto"
    if mode == "auto":
        how = cfg.get("game_layout", "auto")  # on — стример всегда играет
        mode = "game" if how == "on" or how != "off" and found and not found.get("weak") else "face"
        if mode == "game" and how != "on":
            n = cam_share(proj, found)
            mode = "game" if n >= .97 else "mix" if n > .03 else "face"
    if mode == "mix" and (not found or found.get("weak") or not found.get("spans")):
        mode = "face"
    if mode == "game":
        g = {**game_start(cfg, found, sw, sh), **{k: fr[k] for k in ("top_h", "top", "bot") if fr.get("mode") == "game" and fr.get(k)}}
        top_h = min(1400, max(400, int(g["top_h"]))) // 2 * 2
        return {"mode": mode, "top_h": top_h, "top": _box(g["top"], OUT_W / top_h, sw, sh), "bot": _box(g["bot"], OUT_W / (OUT_H - top_h), sw, sh)}
    top_h = int(cfg.get("top_height", 960)) // 2 * 2
    aspect = OUT_W / top_h
    if mode == "hand" and fr.get("top"):
        return {"mode": mode, "top_h": top_h, "top": _box(fr["top"], aspect, sw, sh), "bot": None}
    crop_h = sh / max(1.0, float(cfg.get("top_zoom", 1.0)))
    crop_w = crop_h * aspect
    if crop_w > sw:
        crop_w, crop_h = sw, sw / aspect
    crop_w, crop_h = int(crop_w) // 2 * 2, int(crop_h) // 2 * 2
    keys = _face_keys(proj, cfg, scan, found, crop_w, crop_h)
    if mode == "mix":
        g = mix_boxes(cfg, found, sw, sh, top_h)
        return {"mode": mode, "top_h": top_h, "top": (crop_w, crop_h, keys), "cam": _box(g["top"], aspect, sw, sh),
                "bot": _box(g["bot"], OUT_W / (OUT_H - top_h), sw, sh), "spans": found["spans"]}
    return {"mode": "face", "top_h": top_h, "top": (crop_w, crop_h, keys), "bot": None}


def clip_cfg(proj, cfg):
    """Настройки монтажа этого ролика поверх общих."""
    return {**cfg, **{k: v for k, v in (proj.get("cfg") or {}).items() if k in MONTAGE}}


def recheck(proj_dir, cfg):
    """Ролик собран как обычный, а вебку на этом месте потом нашли в соседнем: ищем ещё раз. True — раскладка изменилась."""
    path = os.path.join(proj_dir, "scene.json")
    old = read_json(path, None)
    if cfg.get("game_layout", "auto") != "auto" or not old or not (old.get("weak") or old.get("none")):
        return False
    if not any(c[4] > os.path.getmtime(path) - 1 for c in scene.known(cfg.get("_streamer"))):
        return False
    new = scene.find(os.path.join(proj_dir, "source.mp4"), cfg)
    if not new or new.get("weak"):
        return False
    write_json(path, new)
    return True


def look(proj_dir, src, cfg):
    """Лица и вебка в исходнике ролика."""
    scan = _cached(proj_dir, "faces.json", lambda: faces.scan(src))
    try:
        path = os.path.join(proj_dir, "scene.json")
        if os.path.exists(path) and (read_json(path, None) or {}).get("ver") != scene.VER:
            os.remove(path)  # искали прежней версией — проверяем по-новому
        found = _cached(proj_dir, "scene.json", lambda: scene.find(src, cfg) or {"none": True, "ver": scene.VER})
        if not found or found.get("none"):
            return scan, None
        if found and not found.get("sure"):
            found["weak"] = True  # до 3.25.1 вебку иногда «угадывали» без рамки — в старых проектах это осталось
    except Exception as e:
        log(f"Вебку искать не получилось: {str(e)[:150]}")
        found = None
    return scan, found


def _src_fps(path):
    try:
        a, b = run([ffprobe_bin(), "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=avg_frame_rate", "-of", "csv=p=0", path]).strip().strip(",").split("/")
        return float(a) / float(b)
    except Exception:
        return 30.0


def mute_ranges(words_out):
    rng = []
    for w in words_out:
        if w.get("mute"):
            rng.append((max(0.0, w["start"] - 0.06), min(w["end"], w["start"] + 1.5) + 0.06))
    return rng


def _glow_chain(strength):
    """Deep glow: светлые места мягко светятся — узкое свечение + широкий ореол (считаем в 1/4 размера, это быстро).
    strength 1–100. Возвращает кусок цепочки фильтров, заканчивающийся запятой."""
    k = strength / 100.0
    thr = int(200 - 70 * k)  # чем сильнее, тем больше светлых мест светится
    lut = f"if(gt(val,{thr}),(val-{thr})*255/{255 - thr},0)"
    w4, h4 = OUT_W // 4, OUT_H // 4
    op = 0.35 + 0.6 * k
    # всё свечение собираем в маленьком размере и накладываем на полный кадр один раз
    return (f"format=gbrp,split[gb][gs];"
            f"[gs]scale={w4}:{h4}:flags=area,lutrgb=r='{lut}':g='{lut}':b='{lut}',split[g1][g2];"
            f"[g1]gblur=sigma=3[gn];[g2]gblur=sigma=14[gw];[gn][gw]blend=all_mode=screen,lutrgb=r='val*{op:.3f}':g='val*{op:.3f}':b='val*{op:.3f}',"
            f"scale={OUT_W}:{OUT_H}:flags=bilinear[gl];"
            f"[gb][gl]blend=all_mode=screen,format=yuv420p,")


def zoom_moments(src, segs, proj, scan, keys, crop_w, crop_h):
    """Когда приближать: самые громкие всплески голоса и пик чата. [(начало, конец, x, y)] — время ролика, точка лица 0..1."""
    import numpy as np
    import pauses
    loud = pauses._loudness(src)
    if len(loud) < 20:
        return []
    k = max(1, int(round(.25 / pauses.HOP)))
    loud = np.convolve(loud, np.ones(k) / k, "same")
    t = np.arange(len(loud)) * pauses.HOP
    keep = np.zeros(len(loud), bool)
    for a, b in segs:
        keep |= (t >= a) & (t < b)
    if not keep.any():
        return []
    base = float(np.median(loud[keep]))
    score = np.where(keep, loud - base, -99.0)
    peak = proj.get("peak")
    if peak is not None:  # рядом с пиком чата момент важнее
        score = score + 5 * np.exp(-((t - (peak - proj["source_offset"])) / 2.0) ** 2)
    total = sum(b - a for a, b in segs)
    limit, out = max(1, int(round(total / 8))), []
    for i in np.argsort(-score):
        if score[i] < 5 or len(out) >= limit:
            break
        j = i
        while j > 0 and i - j < int(.5 / pauses.HOP) and score[j - 1] > score[i] * .55:
            j -= 1  # к началу всплеска
        o = to_output(segs, t[j])
        if o is None or o > total - 1.2 or any(abs(o - q[0]) < 4.5 for q in out):
            continue
        fx, fy, fr = .5, .42, scan["frames"]
        for n in range(int(t[i] / faces.STEP), max(-1, int(t[i] / faces.STEP) - 12), -1):
            if 0 <= n < len(fr) and fr[n]["faces"]:
                left, top = _value_at(keys, t[i], 1), _value_at(keys, t[i], 2)
                q = [((f["cx"] - left) / crop_w, (f["cy"] - top) / crop_h) for f in fr[n]["faces"]]
                q = [z for z in q if 0 < z[0] < 1 and 0 < z[1] < 1]
                if q:
                    fx, fy = min(q, key=lambda z: abs(z[0] - .5))
                break
        out.append((o, min(total, o + 1.7), min(.85, max(.15, fx)), min(.85, max(.15, fy))))
    return sorted(out)


def _zoom_chain(moments, power=.25, fps=30):
    """Приближение без дрожания (perspective двигает картинку дробными пикселями): резко внутрь, подержать, вернуться."""
    if not moments:
        return ""
    env = [f"{power}*clip((on/{fps}-{a:.3f})/0.13,0,1)*clip(({b:.3f}-on/{fps})/0.35,0,1)" for a, b, _, _ in moments]
    x0 = "+".join(f"{e}*{m[2]:.3f}" for e, m in zip(env, moments))
    x1 = "+".join(f"{e}*{1 - m[2]:.3f}" for e, m in zip(env, moments))
    y0 = "+".join(f"{e}*{m[3]:.3f}" for e, m in zip(env, moments))
    y1 = "+".join(f"{e}*{1 - m[3]:.3f}" for e, m in zip(env, moments))
    L, R, T, B = f"W*({x0})", f"W-W*({x1})", f"H*({y0})", f"H-H*({y1})"
    return (f",perspective=x0='{L}':y0='{T}':x1='{R}':y1='{T}':x2='{L}':y2='{B}':x3='{R}':y3='{B}'"
            ":interpolation=cubic:eval=frame")


def _clarity_chain(v):
    """Чёткость и цвет картинки стримера, 0–100."""
    k = max(0, min(100, int(v or 0))) / 100
    return f",unsharp=5:5:{1.3 * k:.2f}:5:5:0,eq=contrast={1 + .10 * k:.3f}:saturation={1 + .38 * k:.3f}:gamma={1 + .06 * k:.3f}" if k else ""


def video_bitrate(cfg, fps=30, balls=False):
    """Битрейт видео. target_mb — вес обычного ролика на 35 сек (0 = максимальное качество без ограничения).
    60 кадров и сотни летящих шариков сжимаются намного хуже, поэтому им даём больше, иначе сыплется вся картинка вместе со стримером.
    Под лимит Telegram (50 МБ) не ужимаем: не влез — в библиотеке будет значок (notify.mark_failed)."""
    mb = float(cfg.get("target_mb", 16) or 0)
    if mb <= 0:
        return None
    v = max(3_000_000, mb * 1024 * 1024 * 8 * 0.94 / 35 - 128_000)
    v *= (1.4 if fps > 30 else 1) * (1.6 if balls else 1)
    return int(min(14_000_000, v))


def _ass_esc(t):
    return str(t).replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def subtitle_y(cfg, top_h, badge=None, sign=None):
    """Центр субтитров. badge — (верх, низ) плашки со ссылкой: если они на одном месте, субтитры встают под неё."""
    pos = cfg.get("subtitle_position", "middle")
    bot_h = OUT_H - top_h
    y = top_h if pos == "middle" else (top_h + bot_h // 2 if pos == "bottom" else top_h // 2)
    y = max(80, min(OUT_H - 80, y + int(cfg.get("subtitle_offset", 0))))
    half = int(int(cfg.get("subtitle_size", 92)) * .55) + 6
    if badge and badge[0] - half < y < badge[1] + half:
        y = badge[1] + half if badge[1] + half < OUT_H - 80 else badge[0] - half
    if sign and sign[0] - half < y < sign[1] + half:  # и под свою надпись
        y = sign[1] + half if sign[1] + half < OUT_H - 80 else sign[0] - half
    return y


def overlay_lines(proj, segs, hook_len, total, top_h, cfg, chat_pics=None, game=False, badge=None, proj_dir="", sign=None):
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
        if game and not top:  # вебка маленькая — чат не закрывает лицо, а идёт вниз по игре
            top, y0 = True, top_h + 40
            an = 9 if right else 7
        sy, half = subtitle_y(cfg, top_h, badge, sign), int(cfg.get("subtitle_size", 92)) * 0.6 + 16
        if not top and sy - half < y0 < sy + half + 200:
            y0 = int(sy - half)  # чат не налезает на субтитры
        if top and y0 - 20 < sy + half and sy - half < y0 + rows * step:
            y0 = int(sy + half + 10)
        for b in sorted((b for b in (badge, sign) if b), reverse=not top):  # и на плашку со ссылкой, и на надпись тоже не налезает
            if top and y0 < b[1] + 10 and y0 + rows * step > b[0]:
                y0 = max(y0, b[1] + 14)
            elif not top and y0 > b[0] - 14 and y0 - rows * step < b[1]:
                y0 = b[0] - 14
        shown, slot_end = 0, [0.0] * rows
        known = {k: os.path.join(proj_dir, v) for k, v in (proj.get("emotes") or {}).items()} if proj_dir else {}
        colors = ["&H00FF8C8C&", "&H0066D9FF&", "&H00A8FF8C&", "&H00FFB48C&", "&H00F08CFF&"]
        last_t = -9
        for idx, (t, nick, msg) in enumerate(proj["chat"]):
            if idx in hidden or not emotes.visible(msg, known):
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
            if chat_pics is not None:  # сообщение картинкой — со смайликами Twitch/7TV
                chat_pics.append({"t0": o, "t1": end, "x": x, "y": yy, "an": an, "nick": str(nick)[:16],
                                  "msg": str(msg), "col": col})
                continue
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


def _pil_ok():
    try:
        import PIL  # noqa: F401
        return True
    except ImportError:
        return False


def _chat_pictures(proj_dir, proj, pics, cfg):
    """Сообщения чата -> PNG-плашки (со смайликами) и цепочка overlay для ffmpeg."""
    if not pics:
        return [], ""
    emap = {k: os.path.join(proj_dir, v) for k, v in (proj.get("emotes") or {}).items()}
    size = int(cfg.get("chat_size", 40))
    bg_a = int(cfg.get("chat_bg", 55))
    pdir = os.path.join(proj_dir, "chatpics")
    os.makedirs(pdir, exist_ok=True)
    first_in = 2 if (proj.get("bg") or {}).get("path") else 1
    inputs, chain, prev = [], "", "{first}"
    for i, p in enumerate(pics):
        c = p["col"].strip("&H")[-6:]
        rgb = (int(c[4:6], 16), int(c[2:4], 16), int(c[0:2], 16))
        img = emotes.bubble(p["nick"], p["msg"], rgb, size, bg_a, emap, max_w=OUT_W - 80)
        path = os.path.join(pdir, f"c{i}.png")
        img.save(path)
        an = p["an"]
        x = p["x"] - img.width if an in (3, 9) else p["x"]
        y = p["y"] if an in (7, 9) else p["y"] - img.height
        # пад ASS-рамки: ASS рисует фон чуть шире текста — сдвигаем так же
        x, y = max(0, x), max(0, y)
        inputs += ["-loop", "1", "-t", f"{p['t1'] + 0.1:.2f}", "-i", os.path.abspath(path)]
        k = first_in + i
        out = f"cp{i}" if i < len(pics) - 1 else ""
        fo = max(p["t0"], p["t1"] - 0.25)
        chain += (f"[{k}:v]format=rgba,fade=in:st={p['t0']:.2f}:d=0.12:alpha=1,"
                  f"fade=out:st={fo:.2f}:d=0.25:alpha=1[ci{i}];"
                  f"[{prev}][ci{i}]overlay={x}:{y}:enable='between(t,{p['t0']:.2f},{p['t1']:.2f})'"
                  + (f"[{out}];" if out else ""))
        prev = out
    return inputs, chain


def render_project(proj_dir, cfg, out_path, quality="final"):
    """Собирает ролик из проекта (исходник с запасом + границы + вырезы + слова + фон)."""
    with open(os.path.join(proj_dir, "project.json"), encoding="utf-8") as f:
        proj = json.load(f)
    cfg = clip_cfg(proj, cfg)
    src = os.path.join(proj_dir, proj.get("source", "source.mp4"))
    segs = segments(proj)
    # границы кусков — ровно по кадрам (1/30 сек), чтобы звук и картинка резались одинаково и не разъезжались
    segs = [(round(x * 30) / 30, round(y * 30) / 30) for x, y in segs]
    segs = [(x, y) for x, y in segs if y > x]
    if not segs:
        raise RuntimeError("После вырезов ничего не осталось")
    off = proj["source_offset"]
    hook = None  # хук в начале убран (3.16)
    hook_seg = (hook[0] - off, hook[1] - off) if hook else None
    hook_len = (hook_seg[1] - hook_seg[0]) if hook_seg else 0.0
    total = sum(y - x for x, y in segs) + hook_len

    scan, found = look(proj_dir, src, cfg)
    p = plan(proj, cfg, scan, found)
    game, mix = p["mode"] == "game", p["mode"] == "mix"
    top_h = p["top_h"]
    bot_h = OUT_H - top_h
    crop_w, crop_h, keys = p["top"]

    # фон снизу: тот же, что был (с новой длиной), или подобрать
    bg = proj.get("bg") or {}
    if game:  # снизу игра — фон не нужен
        bg = {"note": "вебка и игра"}
    elif not bg.get("path") or not os.path.exists(bg["path"]) or "anim_cache" in str(bg.get("path")):
        path, off, note = pick_background(proj_dir, 0, total, cfg, bot_h, bg.get("balls"))
        bg = {"path": path, "offset": off, "note": note}
    elif bg.get("path"):
        d = probe_duration(bg["path"])
        if bg.get("offset", 0) + total > d - 0.5:
            bg["offset"] = max(0.0, random.uniform(0, max(0.0, d - total - 1)))
    if not game:
        proj["bg"] = bg
    proj["layout"] = p["mode"]
    proj["duration"] = round(total, 2)
    with open(os.path.join(proj_dir, "project.json"), "w", encoding="utf-8") as f:
        json.dump(proj, f, ensure_ascii=False, indent=1)

    words_out = [{**w, "start": w["start"] + hook_len, "end": w["end"] + hook_len} for w in output_words(proj, segs)]
    if hook_seg:  # слова хука — в самом начале ролика
        hw = output_words({**proj, "start": hook[0], "end": hook[1], "cuts": []}, [hook_seg])
        words_out = hw + words_out
    chat_pics = [] if _pil_ok() else None
    plate = badge = text_pic = sign = None
    try:
        plate = link.image(cfg, proj.get("streamer") or "") if chat_pics is not None else None
    except Exception as e:
        log(f"Плашка со ссылкой пропущена: {str(e)[:120]}")
    if plate:
        px, py = link.place(cfg, top_h, plate.width, plate.height)
        badge = (py, py + plate.height)
        plate.save(os.path.join(proj_dir, "link.png"))
    try:
        text_pic = caption.image(cfg, proj.get("streamer") or "") if chat_pics is not None else None
    except Exception as e:
        log(f"Надпись пропущена: {str(e)[:120]}")
    if text_pic:
        nx, ny = caption.place(cfg, top_h, text_pic.width, text_pic.height)
        sign = (ny, ny + text_pic.height)
        text_pic.save(os.path.join(proj_dir, "note.png"))
    extra = overlay_lines(proj, segs, hook_len, total, top_h, cfg, chat_pics, game or mix, badge, proj_dir, sign)
    pic_inputs, pic_chain = _chat_pictures(proj_dir, {**proj, "bg": bg}, chat_pics or [], cfg)
    ass = os.path.join(proj_dir, "subs.ass")
    y = subtitle_y(cfg, top_h, badge, sign)
    write_ass(ass, words_out, 0.0, total, cfg, y, extra)

    # куски идут по порядку — выбираем их одним проходом (select), а не отдельными trim + concat:
    # так ffmpeg не держит в памяти тысячи кадров «на потом» (раньше доходило до 3–5 ГБ)
    all_segs = segs
    def on_clip(ks):
        out, o = [], 0.0
        for x, y2 in all_segs:
            out += [(o + t, a, b) for t, a, b in _keys_for(ks, x, y2)]
            o += y2 - x
        return out
    kk_all = on_clip(keys)
    # mix: когда в готовом ролике вебка в углу
    small, o = [], 0.0
    for x, y2 in all_segs:
        small += [(o + max(x, a) - x, o + min(y2, b) - x) for a, b in (p.get("spans") or []) if mix and min(y2, b) - max(x, a) > .001]
        o += y2 - x
    small_on = _any([f"gte(t,{a - .002:.4f})*lt(t,{b - .002:.4f})" for a, b in small]) if small else "0"
    zooms = []
    if cfg.get("zoom_moments"):
        try:
            zooms = zoom_moments(src, all_segs, proj, scan, keys, crop_w, crop_h)
            zooms = [z for z in zooms if not any(a < z[1] and z[0] < b for a, b in small)]  # где вебка в углу, лицо и так крупно
        except Exception as e:
            log(f"Приближение в моментах пропущено: {str(e)[:120]}")
    # читаем только нужную часть исходника, а не весь запас для редактора
    skip = max(0, int(all_segs[0][0]) - 1)
    span = all_segs[-1][1] - skip + 1
    sel = _any([f"gte(t,{x - skip - 0.001:.4f})*lt(t,{y2 - skip - 0.001:.4f})" for x, y2 in all_segs])
    smooth = cfg.get("smooth", "off") == "strong" and quality == "final"
    fps_out = 60 if smooth else 30
    fps_in = 60 if smooth and (game or mix) and _src_fps(src) > 45 else 30  # у игры обычно свои 60 кадров — дорисовывать не нужно
    if fps_in == 60:
        smooth = False
    crop = lambda w, h, ks: f"crop={w}:{h}:'{_piecewise(ks, 1)}':'{_piecewise(ks, 2)}'"
    second = ""
    if mix:  # поверх крупного плана в нужное время кладём вебку из угла
        cw, ch, ck = p["cam"]
        second = (f",format=yuv420p[tf];[gc]{crop(cw, ch, on_clip(ck))},scale={OUT_W}:{top_h}:flags=lanczos,setsar=1,format=yuv420p[tc];"
                  f"[tf][tc]overlay=0:0:enable='{small_on}'")
    parts = [
        f"[0:v]fps={fps_in},select='{sel}',setpts=N/{fps_in}/TB{',split=3[ga][gb][gc];[ga]' if mix else ',split[ga][gb];[ga]' if game else ','}"
        f"{crop(crop_w, crop_h, kk_all)},"
        f"scale={OUT_W}:{top_h}:flags=lanczos,setsar=1{_zoom_chain(zooms, fps=fps_in)}{second}{_clarity_chain(cfg.get('clarity'))}[top0];"
        f"[0:a]aresample=48000:async=1:first_pts=0,asetnsamples=n=160:p=0,aselect='{sel}',asetpts=N/SR/TB[acat];"]
    labels = []
    mutes = mute_ranges(words_out) if cfg.get("mute_swears", True) else []
    vol = ""
    if mutes:
        cond = _any([f"between(t,{a:.2f},{b:.2f})" for a, b in mutes])
        vol = f"asetnsamples=n=256:p=0,volume=enable='{cond}':volume=0,"  # мелкие кадры звука — тишина ровно по слову
    fonts_rel = os.path.relpath(FONTS, proj_dir).replace("\\", "/")
    glow = max(0, min(100, int(cfg.get("glow", 0) or 0)))
    # плавность как Pixel Motion + motion blur в AE: дорисовываем кадры до 120 и смешиваем по 4 в 60 (только стример)
    # движение считаем в половинном размере: на глаз почти то же, а в разы быстрее
    top_fx = (f"scale={OUT_W // 2}:{top_h // 4 * 2},"
              "minterpolate=fps=120:mi_mode=mci:mc_mode=obmc:me_mode=bidir:vsbmc=0,tmix=frames=4,fps=60,"
              f"scale={OUT_W}:{top_h}:flags=lanczos,unsharp=5:5:0.5,setsar=1" if smooth else "null")
    glow_fx = _glow_chain(glow) if glow else ""
    ball_fit = ""
    is_balls = bool(bg.get("path")) and os.path.basename(os.path.dirname(str(bg["path"]))) == "balls"
    if bot_h < 960 and is_balls:  # низ узкий — уменьшаем круг целиком, а не обрезаем
        ball_fit = f"crop={OUT_W}:960,scale=-2:{bot_h},pad={OUT_W}:{bot_h}:(ow-iw)/2:0:0x0b0b0d,"
    if game:
        gw, gh, gk = p["bot"]
        low = (f"[top0]{top_fx}[top];[gb]{crop(gw, gh, on_clip(gk))},scale={OUT_W}:{bot_h}:flags=lanczos,setsar=1,fps={fps_out}[bot];")
    bot_name, under = "bot", ""
    if mix:  # снизу фон, а пока вебка в углу — то, что на экране у стримера
        gw, gh, gk = p["bot"]
        bot_name = "bf"
        under = (f"[gb]{crop(gw, gh, on_clip(gk))},scale={OUT_W}:{bot_h}:flags=lanczos,setsar=1,fps={fps_out},format=yuv420p[bg0];"
                 f"[bf]format=yuv420p[bf0];[bf0][bg0]overlay=0:0:enable='{small_on}'[bot];")
    link_fx = ""
    if plate:  # плашка под субтитрами и чатом; её картинка — следующий вход
        n_in = (2 if bg.get("path") else 1) + pic_inputs.count("-i")
        link_fx = f"null[lk0];[lk0][{n_in}:v]overlay={px}:{py},"
        pic_inputs = [*pic_inputs, "-i", os.path.join(os.path.abspath(proj_dir), "link.png")]
    if text_pic:
        n_in = (2 if bg.get("path") else 1) + pic_inputs.count("-i")
        w = caption.when(cfg, total)
        show = f":enable='between(t,{w[0]:.3f},{w[1]:.3f})'" if w else ""
        link_fx += f"null[nt0];[nt0][{n_in}:v]overlay={nx}:{ny}{show},"
        pic_inputs = [*pic_inputs, "-i", os.path.join(os.path.abspath(proj_dir), "note.png")]
    graph = (
        "".join(parts) +
        (low if game else f"[top0]{top_fx}[top];[1:v]{ball_fit}scale={OUT_W}:{bot_h}:force_original_aspect_ratio=increase,crop={OUT_W}:{bot_h},"
         f"setsar=1,fps={fps_out}[{bot_name}];" if bg.get("path") else
         # фонов нет — снизу тот же стример, увеличенный и размытый
         f"[top0]split[top1][tb];[top1]{top_fx}[top];"
         f"[tb]scale={OUT_W}:{bot_h}:force_original_aspect_ratio=increase,crop={OUT_W}:{bot_h},"
         f"boxblur=20:2,eq=brightness=-0.08,setsar=1,fps={fps_out}[{bot_name}];") + under +
        f"[top][bot]vstack=2,{glow_fx}{link_fx}subtitles={os.path.basename(ass)}:fontsdir={fonts_rel}"
        f"{'[v0];' + pic_chain.format(first='v0') if pic_chain else ''}[v];"
        f"[acat]{vol}loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]"
    )
    graph_file = os.path.join(proj_dir, "graph.txt")
    with open(graph_file, "w", encoding="utf-8") as f:
        f.write(graph)
    tmp_out = out_path + ".part"
    bg_in = (["-stream_loop", "-1", "-ss", f"{bg.get('offset', 0):.2f}", "-i", os.path.abspath(bg["path"])]
             if bg.get("path") else [])
    cmd = [ffmpeg_bin(), "-y", "-v", "error", "-ss", str(skip), "-t", f"{span:.3f}", "-i", os.path.abspath(src), *bg_in,
           *pic_inputs, "-filter_complex_script", os.path.basename(graph_file),
           "-map", "[v]", "-map", "[a]", "-t", f"{total:.3f}",
           *video_encoder_args(quality, video_bitrate(cfg, fps_out, is_balls or game or mix)), "-r", str(fps_out), "-c:a", "aac", "-b:a", "128k",
           "-movflags", "+faststart", "-f", "mp4", os.path.abspath(tmp_out)]
    try:
        try:
            run(cmd, cwd=proj_dir, grow=tmp_out, stall=300)
        except RuntimeError as e:
            if "filter_complex_script" not in str(e) and "Unrecognized option" not in str(e):
                raise
            cmd[cmd.index("-filter_complex_script")] = "-/filter_complex"
            run(cmd, cwd=proj_dir, grow=tmp_out, stall=300)
        for k in range(25):  # старый ролик может быть открыт в плеере
            try:
                os.replace(tmp_out, out_path)
                break
            except PermissionError:
                if k == 24:
                    raise RuntimeError(f"Файл {os.path.basename(out_path)} открыт в другой программе. Закрой его и собери ролик ещё раз.")
                time.sleep(.2)
    finally:
        if os.path.exists(tmp_out):
            try:
                os.remove(tmp_out)
            except OSError:
                pass
    return bg.get("note", "") + (" · раскладка меняется вместе со стримом" if mix else "")
