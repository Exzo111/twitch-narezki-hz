"""Плашка со ссылкой на экране: значок (готовый или своя картинка) и текст, например «twitch: ник»."""
import io
import os
import re

from util import APP_DIR, ICONS

BUILTIN = ["twitch", "youtube", "tiktok", "telegram", "instagram", "discord", "vk", "kick", "boosty"]
OUT_W, OUT_H = 1080, 1920


def icon_path(name):
    name = str(name or "")
    if name in BUILTIN:
        return os.path.join(APP_DIR, "ui", "icons", name + ".png")
    if name.startswith("my:"):
        p = os.path.join(ICONS, os.path.basename(name[3:]))
        return p if os.path.isfile(p) else None
    return None


def my_icons():
    try:
        return ["my:" + f for f in sorted(os.listdir(ICONS)) if f.lower().endswith(".png")]
    except OSError:
        return []


def add_icon(raw):
    """Своя картинка (байты png/jpg/webp) → значок в папке «значки». Возвращает его имя."""
    from PIL import Image, ImageOps
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(raw))).convert("RGBA")
    box = im.getchannel("A").point(lambda v: 255 if v > 8 else 0).getbbox()  # прозрачные поля обрезаем
    if not box:
        raise ValueError("картинка полностью прозрачная")
    im = im.crop(box)
    im.thumbnail((512, 512), Image.LANCZOS)
    os.makedirs(ICONS, exist_ok=True)
    n = 1 + max([int(m.group(1)) for m in (re.match(r"(\d+)\.png$", f) for f in os.listdir(ICONS)) if m] or [0])
    im.save(os.path.join(ICONS, f"{n}.png"))
    return f"my:{n}.png"


def text_of(cfg, nick):
    return " ".join(str(cfg.get("link_text") or "").replace("{ник}", nick or "").split())[:60]


def image(cfg, nick=""):
    """Готовая плашка картинкой (RGBA) или None, если она выключена или пустая."""
    from PIL import Image, ImageDraw
    from emotes import _font
    if not cfg.get("link_on"):
        return None
    text = text_of(cfg, nick)
    size = max(20, min(120, int(cfg.get("link_size", 50))))
    plate = cfg.get("link_style") == "plate"
    ic, path = None, icon_path(cfg.get("link_icon"))
    if path:
        ic = Image.open(path).convert("RGBA")
        h = round(size * (1.35 if plate else 1.6))
        w = max(1, round(ic.width * h / ic.height))
        if w > h * 4:
            w, h = h * 4, max(1, round(h * 4 * h / w))
        ic = ic.resize((w, h), Image.LANCZOS)
    if not text and not ic:
        return None
    st = 0 if plate else max(2, round(size * .11))
    probe = ImageDraw.Draw(Image.new("RGBA", (4, 4)))
    while True:
        font = _font(size)
        tw = int(probe.textlength(text, font=font)) + 2 * st if text else 0
        gap = round(size * .22) if ic and text else 0
        total = (ic.width if ic else 0) + gap + tw
        if total <= 1000 or size <= 20:
            break
        size -= 2
    asc, desc = font.getmetrics()
    px, py = (round(size * .5), round(size * .24)) if plate else (4, 4)
    H = max(ic.height if ic else 0, asc + desc + 2 * st if text else 0) + 2 * py
    im = Image.new("RGBA", (total + 2 * px, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    if plate:
        d.rounded_rectangle((0, 0, im.width - 1, H - 1), radius=H // 3, fill=(12, 12, 14, 205))
    x = px
    if ic:
        im.alpha_composite(ic, (x, (H - ic.height) // 2))
        x += ic.width + gap
    if text:
        c = str(cfg.get("link_color") or "FFFFFF")
        d.text((x + st, (H - asc - desc) // 2), text, font=font, fill=tuple(int(c[i:i + 2], 16) for i in (0, 2, 4)) + (255,),
               stroke_width=st, stroke_fill=(0, 0, 0, 255))
    return im


def place(cfg, top_h, w, h):
    """Левый верхний угол плашки. Наверху и внизу отступаем от кнопок и подписи TikTok."""
    y = {"top": 190, "bottom": OUT_H - 480}.get(cfg.get("link_pos"), top_h) + int(cfg.get("link_y", 0) or 0)
    x = OUT_W // 2 + int(cfg.get("link_x", 0) or 0)
    return int(min(max(8, x - w // 2), max(8, OUT_W - w - 8))), int(min(max(8, y - h // 2), OUT_H - h - 8))
