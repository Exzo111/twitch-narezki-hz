"""Смайлики Twitch, 7TV, BTTV и FFZ: достаём картинки из чата и рисуем сообщения чата с ними."""
import base64
import json
import os
import re

from util import FONTS, log

SAFE = re.compile(r"[^\w.-]+")


def extract(chat_json, out_dir):
    """Картинки смайликов, вшитые TwitchDownloader в файл чата (флаг --embed-images) -> {название: путь}."""
    try:
        with open(chat_json, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    emb = data.get("embeddedData") or data.get("embedded_data") or {}
    # у смайликов Twitch в списке бывает только id — названия берём из сообщений чата
    first_names = {}
    for c in data.get("comments", []):
        for fr in (c.get("message") or {}).get("fragments") or []:
            emo = fr.get("emoticon") or {}
            eid = emo.get("emoticon_id") or emo.get("id")
            if eid and fr.get("text"):
                first_names[str(eid)] = fr["text"].strip()
    out = {}
    os.makedirs(out_dir, exist_ok=True)
    for kind in ("firstParty", "thirdParty"):
        for e in emb.get(kind) or []:
            name = (e.get("name") or first_names.get(str(e.get("id"))) or "").strip()
            raw = e.get("data")
            if not name or not raw or " " in name or name in out:
                continue
            try:
                blob = base64.b64decode(raw)
            except ValueError:
                continue
            ext = ".gif" if blob[:3] == b"GIF" else ".webp" if blob[8:12] == b"WEBP" else ".png"
            path = os.path.join(out_dir, SAFE.sub("_", name)[:40] + "_" + str(len(out)) + ext)
            with open(path, "wb") as f:
                f.write(blob)
            out[name] = path
    if out:
        log(f"Смайлики чата: {len(out)} шт. (Twitch, 7TV, BTTV, FFZ)")
    return out


def used_in(messages, emote_map):
    """Какие смайлики встречаются в этих сообщениях."""
    used = {}
    for msg in messages:
        for tok in str(msg).split():
            if tok in emote_map:
                used[tok] = emote_map[tok]
    return used


# ---------------------------------------------------------------- сообщения чата картинкой

def _font(size):
    from PIL import ImageFont
    cands = [os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "arialbd.ttf"),
             os.path.join(FONTS, "arialbd.ttf"), "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
             os.path.join(FONTS, "ariblk.ttf")]
    for p in cands:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                continue
    return ImageFont.load_default()


_EMO_CACHE = {}


def _emote(path, h):
    from PIL import Image
    key = (path, h)
    if key not in _EMO_CACHE:
        try:
            im = Image.open(path)
            im.seek(0)  # у анимированных — первый кадр
            im = im.convert("RGBA")
            w = max(1, int(im.width * h / max(1, im.height)))
            _EMO_CACHE[key] = im.resize((w, h), Image.LANCZOS)
        except Exception:
            _EMO_CACHE[key] = None
    return _EMO_CACHE[key]


def bubble(nick, msg, nick_rgb, size, bg_alpha, emote_map, max_w=900):
    """Плашка сообщения: «ник: текст» со смайликами-картинками. Возвращает RGBA-картинку PIL."""
    from PIL import Image, ImageDraw
    font = _font(size)
    eh = int(size * 1.25)
    pad_x, pad_y = int(size * 0.32), int(size * 0.2)
    space = int(size * 0.28)
    items = [("text", nick + ":", nick_rgb)]
    for tok in str(msg).split():
        if tok in emote_map and emote_map[tok]:
            im = _emote(emote_map[tok], eh)
            if im is not None:
                items.append(("img", im, None))
                continue
        items.append(("text", tok, (255, 255, 255)))
    # раскладка в одну строку, длинное обрезаем многоточием
    tmp = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    placed, x = [], 0
    for kind, v, col in items:
        w = v.width if kind == "img" else int(tmp.textlength(v, font=font))
        if x + w > max_w - 2 * pad_x:
            if kind == "text":
                while v and x + int(tmp.textlength(v + "…", font=font)) > max_w - 2 * pad_x:
                    v = v[:-1]
                if v:
                    placed.append((kind, v + "…", col, x))
            else:
                placed.append(("text", "…", (255, 255, 255), x))
            break
        placed.append((kind, v, col, x))
        x += w + space
    width = max(1, x - space) + 2 * pad_x
    asc, desc = font.getmetrics()
    line_h = max(asc + desc, eh if any(k == "img" for k, *_ in placed) else 0)
    height = line_h + 2 * pad_y
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, width - 1, height - 1), radius=int(size * 0.28),
                        fill=(0, 0, 0, int(255 * max(0, min(100, bg_alpha)) / 100)))
    for kind, v, col, px in placed:
        if kind == "img":
            img.alpha_composite(v, (pad_x + px, pad_y + (line_h - v.height) // 2))
        else:
            d.text((pad_x + px, pad_y + (line_h - asc - desc) // 2), v, font=font, fill=col + (255,))
    return img
