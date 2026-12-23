"""Своя надпись на экране: любой текст в несколько строк, со смайликами, шрифтом, цветом, подложкой и наклоном."""
import os

from link import OUT_H, OUT_W, _fade, _num, _rgb
from util import FONTS

# шрифты, которые есть в любой Windows 10/11 и умеют кириллицу
FACES = {"arial": "arialbd.ttf", "black": "ariblk.ttf", "impact": "impact.ttf", "comic": "comicbd.ttf", "script": "segoescb.ttf", "mono": "consolab.ttf"}
MAX = 200


def text_of(cfg, nick):
    t = str(cfg.get("note_text") or "").replace("{ник}", nick or "").replace("\r", "")
    lines = [" ".join(x.split()) for x in t[:MAX].split("\n")][:8]
    while lines and not lines[-1]:
        lines.pop()
    while lines and not lines[0]:
        lines.pop(0)
    if cfg.get("note_upper"):
        lines = [x.upper() for x in lines]
    return lines


def _face(name, size):
    from PIL import ImageFont
    from emotes import _font
    f = FACES.get(name, FACES["arial"])
    for d in (os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"), FONTS):
        p = os.path.join(d, f)
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                pass
    return _font(size)


def _pieces(line, h):
    """Строка → куски: обычный текст и цветные смайлики картинками (обычные шрифты рисуют вместо них квадраты)."""
    from emotes import _JUNK, EMOJI, _emoji
    out, pos = [], 0
    for m in [*EMOJI.finditer(line), None]:
        t = _JUNK.sub("", line[pos:m.start() if m else len(line)])
        if t:
            out.append(("text", t))
        if m:
            e = _emoji(m.group(0), int(h * 1.05))
            if e is not None:
                out.append(("img", e))
            pos = m.end()
    return out


def image(cfg, nick=""):
    """Надпись картинкой (RGBA) или None, если выключена или пустая. Рисуем вдвое крупнее и уменьшаем — размер меняется плавно."""
    from PIL import Image, ImageDraw
    if not cfg.get("note_on"):
        return None
    lines = text_of(cfg, nick)
    if not lines:
        return None
    K = 2
    size = _num(cfg, "note_size", 64, 24, 180)
    plate = cfg.get("note_style") == "plate"
    ow = 0 if plate else _num(cfg, "note_outline", 10, 0, 25) / 100
    probe = ImageDraw.Draw(Image.new("RGBA", (4, 4)))
    room = (1000 - (size * .9 if plate else 0)) * K

    def width(ps, font):
        return sum(probe.textlength(v, font=font) if k == "text" else v.width for k, v in ps)

    def layout(size):
        s = size * K
        font = _face(cfg.get("note_font"), max(8, round(s)))
        out = []
        for ln in lines:  # длинную строку переносим по словам
            cur = ""
            for w in ln.split(" "):
                t = (cur + " " + w).strip()
                if cur and width(_pieces(t, s), font) > room:
                    out.append(cur)
                    cur = w
                else:
                    cur = t
            out.append(cur)
        rows = [_pieces(x, s) for x in out]
        return font, rows, [width(r, font) for r in rows]

    font, rows, ws = layout(size)
    asc, desc = font.getmetrics()
    k = min(1, room / max(1, *ws), 1500 * K / ((asc + desc) * len(rows)))
    if k < 1:  # одно слово шире кадра или слишком много строк — уменьшаем
        size = max(12, size * k * .98)
        font, rows, ws = layout(size)
        asc, desc = font.getmetrics()
    s = size * K
    st = round(s * ow)
    lh = round((asc + desc) * .98)
    px, py = (round(s * .45), round(s * .22)) if plate else (4 * K, 4 * K)
    W, H = round(max(ws)) + 2 * (px + st), lh * len(rows) + 2 * (py + st)
    ly = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ly)
    if plate:
        d.rounded_rectangle((0, 0, W - 1, H - 1), radius=round(min(H / 2, s * .35)), fill=_rgb(cfg.get("note_plate_color"), "000000") + (255,))
    fill, edge = _rgb(cfg.get("note_color"), "FFFFFF") + (255,), _rgb(cfg.get("note_outline_color"), "000000") + (255,)
    al = cfg.get("note_align", "center")
    for only_edge in ((True, False) if st else (False,)):  # сначала вся обводка, потом все буквы: соседние буквы не перекрываются
        for i, r in enumerate(rows):
            free = W - 2 * (px + st) - ws[i]
            x, y = px + st + (0 if al == "left" else free if al == "right" else free / 2), py + st + i * lh
            for kind, v in r:
                if kind == "text":
                    d.text((round(x), y), v, font=font, fill=edge if only_edge else fill, stroke_width=st if only_edge else 0, stroke_fill=edge)
                    x += probe.textlength(v, font=font)
                else:
                    if not only_edge:
                        ly.alpha_composite(v, (max(0, round(x)), max(0, round(y + (asc + desc - v.height) / 2))))
                    x += v.width
    ly = _fade(ly, 1 - _num(cfg, "note_fade", 0, 0, 100) / 100)
    ang = _num(cfg, "note_angle", 0, -45, 45)
    if ang:
        ly = ly.rotate(-ang, resample=Image.BICUBIC, expand=True)
    return ly.resize((max(1, round(ly.width / K)), max(1, round(ly.height / K))), Image.LANCZOS)


def place(cfg, top_h, w, h):
    """Левый верхний угол надписи."""
    y = {"seam": top_h, "bottom": OUT_H - 480, "middle": OUT_H // 2}.get(cfg.get("note_pos"), 220) + int(cfg.get("note_y", 0) or 0)
    x = OUT_W // 2 + int(cfg.get("note_x", 0) or 0)
    if cfg.get("link_on") and cfg.get("link_pos", "seam") == cfg.get("note_pos") and not (cfg.get("note_x") or cfg.get("note_y") or cfg.get("link_x") or cfg.get("link_y")):
        y += h // 2 + int(cfg.get("link_size", 50) or 50) + 14  # там же стоит ссылка — встаём под неё
    return int(min(max(8, x - w // 2), max(8, OUT_W - w - 8))), int(min(max(8, y - h // 2), max(8, OUT_H - h - 8)))


def when(cfg, total):
    """Когда надпись видна: (с, по) в секундах ролика или None — всё время."""
    sec = _num(cfg, "note_secs", 4, 1, 30)
    w = cfg.get("note_when")
    if w not in ("start", "end") or sec >= total:
        return None
    return (0.0, sec) if w == "start" else (total - sec, total + 1)
