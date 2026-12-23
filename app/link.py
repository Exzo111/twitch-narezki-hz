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


def _num(cfg, key, default, lo, hi):
    v = cfg.get(key)
    try:
        return max(lo, min(hi, float(default if v is None else v)))
    except (TypeError, ValueError):
        return default


def _rgb(v, default):
    v = str(v or "")
    v = v if re.fullmatch(r"[0-9A-Fa-f]{6}", v) else default
    return tuple(int(v[i:i + 2], 16) for i in (0, 2, 4))


def _fade(im, k):
    if k < 1:
        im.putalpha(im.getchannel("A").point([round(v * k) for v in range(256)]))
    return im


def image(cfg, nick=""):
    """Готовая плашка картинкой (RGBA) или None, если она выключена или пустая.
    Рисуем втрое крупнее и уменьшаем: так размер и обводка меняются плавно, а не по целому пикселю."""
    from PIL import Image, ImageDraw
    from emotes import _font
    if not cfg.get("link_on"):
        return None
    K = 3
    text = text_of(cfg, nick)
    size = _num(cfg, "link_size", 50, 20, 120)
    plate = cfg.get("link_style") == "plate"
    ow = 0 if plate else _num(cfg, "link_outline", 11, 0, 25) / 100  # толщина обводки — доля от размера
    src, path = None, icon_path(cfg.get("link_icon"))
    if path:
        src = Image.open(path).convert("RGBA")
    if not text and not src:
        return None
    probe = ImageDraw.Draw(Image.new("RGBA", (4, 4)))

    def measure(size):
        s = size * K
        iw = ih = 0
        if src:
            ih = s * (1.35 if plate else 1.6)
            iw = src.width * ih / src.height
            if iw > ih * 4:
                iw, ih = ih * 4, ih * 4 * src.height / src.width
        font = _font(max(8, round(s)))
        st = round(s * ow)
        tw = probe.textlength(text, font=font) + 2 * st if text else 0
        gap = s * .22 if src and text else 0
        return iw, ih, font, st, tw, gap, iw + gap + tw

    m = measure(size)
    if m[-1] > 1000 * K:  # длинный текст не должен вылезти за кадр
        size = max(20, size * 1000 * K / m[-1])
        m = measure(size)
    iw, ih, font, st, tw, gap, total = m
    s = size * K
    asc, desc = font.getmetrics()
    px, py = (s * .5, s * .24) if plate else (4 * K, 4 * K)
    W = int(-(-(total + 2 * px) // K)) * K
    H = int(-(-(max(ih, asc + desc + 2 * st if text else 0) + 2 * py) // K)) * K
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    if plate:
        ImageDraw.Draw(im).rounded_rectangle((0, 0, W - 1, H - 1), radius=H // 3, fill=(12, 12, 14, 205))
    if src:
        ic = _fade(src.resize((max(1, round(iw)), max(1, round(ih))), Image.LANCZOS), 1 - _num(cfg, "link_icon_fade", 0, 0, 100) / 100)
        im.alpha_composite(ic, (round(px), (H - ic.height) // 2))
    if text:
        # отдельным слоем: прозрачность ложится на буквы вместе с обводкой, и обводка не просвечивает сквозь них
        ly = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(ly).text((round(px + iw + gap) + st, (H - asc - desc) // 2), text, font=font, fill=_rgb(cfg.get("link_color"), "FFFFFF") + (255,),
                                stroke_width=st, stroke_fill=_rgb(cfg.get("link_outline_color"), "000000") + (255,))
        im.alpha_composite(_fade(ly, 1 - _num(cfg, "link_text_fade", 0, 0, 100) / 100))
    return im.resize((W // K, H // K), Image.LANCZOS)


def place(cfg, top_h, w, h):
    """Левый верхний угол плашки. Наверху и внизу отступаем от кнопок и подписи TikTok."""
    y = {"top": 190, "bottom": OUT_H - 480}.get(cfg.get("link_pos"), top_h) + int(cfg.get("link_y", 0) or 0)
    x = OUT_W // 2 + int(cfg.get("link_x", 0) or 0)
    return int(min(max(8, x - w // 2), max(8, OUT_W - w - 8))), int(min(max(8, y - h // 2), OUT_H - h - 8))
