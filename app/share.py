"""Экспорт и импорт настроек файлом, чтобы делиться с друзьями.

В файл идут только настройки из списка KEYS, поэтому ключи Telegram, Twitch и нейросетей попасть в него не могут.
Файл приходит от чужого человека: берём только знакомые настройки и держим числа в пределах ползунков."""
import base64
import json
import math
import re

APP, KIND = "StreamClipper", "настройки"
MAX_FILE = 4 * 1048576
# пределы ползунков из index.html (поменял там — поменяй и здесь)
LIMITS = {"clips_per_stream": (3, 20), "min_clip_seconds": (8, 30), "max_clip_seconds": (20, 90), "end_padding_seconds": (0, 5), "chat_delay_seconds": (2, 15),
          "top_height": (700, 1200), "top_zoom": (1, 1.8), "target_mb": (12, 60), "clarity": (0, 100), "glow": (0, 100), "subtitle_size": (50, 140),
          "subtitle_words": (1, 3), "subtitle_offset": (-400, 400), "subtitle_outline": (0, 16), "chat_size": (28, 64), "chat_rows": (1, 5),
          "chat_seconds": (1.5, 5), "chat_bg": (0, 100), "chat_max": (4, 30), "speaker_speed": (1, 10), "max_pause": (.3, 1.5),
          "link_size": (24, 100), "link_outline": (0, 25), "link_text_fade": (0, 90), "link_icon_fade": (0, 90), "link_x": (-500, 500), "link_y": (-900, 900),
          "note_size": (24, 180), "note_outline": (0, 25), "note_fade": (0, 90), "note_angle": (-45, 45), "note_x": (-500, 500), "note_y": (-900, 900), "note_secs": (1, 30)}
ONE_OF = {"subtitle_quality": ("fast", "good", "best"), "subtitle_position": ("middle", "bottom", "top")}
TEXT = {"link_text": 60, "note_text": 200, "subtitle_dictionary": 2000}


class BadFile(Exception):
    pass


def keys():
    from gui import OWN_KEYS
    from render import MONTAGE
    return OWN_KEYS + MONTAGE


def pack(cfg, version, name=""):
    """Настройки → содержимое файла."""
    import link
    d = {"app": APP, "kind": KIND, "version": version, "name": name, "settings": {k: cfg[k] for k in keys() if k in cfg}, "balls": list(cfg.get("balls") or [])}
    icon = str(cfg.get("link_icon") or "")
    if icon.startswith("my:"):  # своя картинка-значок едет внутри файла
        p = link.icon_path(icon)
        if p:
            with open(p, "rb") as f:
                d["icon"] = base64.b64encode(f.read()).decode()
    return json.dumps(d, ensure_ascii=False, indent=1)


def unpack(raw, clean, bools):
    """Содержимое файла → {"settings", "balls", "icon", "name", "version"}. Не наш или испорченный файл — BadFile."""
    import balls
    import link
    if len(raw) > MAX_FILE:
        raise BadFile("Файл слишком большой, это не настройки StreamClipper")
    try:
        d = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        raise BadFile("Файл не читается: это не настройки StreamClipper или он повреждён")
    if not isinstance(d, dict) or d.get("app") != APP or d.get("kind") != KIND or not isinstance(d.get("settings"), dict):
        raise BadFile("Это не файл настроек StreamClipper")
    got = {}
    for k, v in d["settings"].items():
        if k not in keys() or isinstance(v, (list, dict)) or v is None:
            continue
        if k in LIMITS:
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                continue
            v = min(max(v, LIMITS[k][0]), LIMITS[k][1])
        elif k in bools and not isinstance(v, bool) or k in ONE_OF and v not in ONE_OF[k]:
            continue
        elif k in TEXT:
            v = re.sub(r"[\x00-\x09\x0b-\x1f]+" if k == "note_text" else r"[\x00-\x1f]+", " ", str(v))[:TEXT[k]]
        got[k] = v
    got = clean(got, keys())
    if got.get("min_clip_seconds", 0) >= got.get("max_clip_seconds", 999):
        got["min_clip_seconds"] = max(8, got["max_clip_seconds"] - 5)
    icon = None
    if str(got.get("link_icon") or "").startswith("my:"):
        got.pop("link_icon")
        try:
            icon = base64.b64decode(str(d.get("icon") or ""), validate=True) or None
        except ValueError:
            pass
    elif got.get("link_icon") and got["link_icon"] not in link.BUILTIN:
        got.pop("link_icon")
    if not got:
        raise BadFile("В файле нет ни одной знакомой настройки")
    bl = d.get("balls")
    return {"settings": got, "icon": icon, "balls": [k for k in balls.SCENES if k in bl] if isinstance(bl, list) else None,
            "name": re.sub(r"\s+", " ", str(d.get("name") or ""))[:40], "version": str(d.get("version") or "")[:12]}


def join_words(a, b):
    """Словари складываем: свои слова не пропадают, чужие добавляются."""
    out = {}
    for w in re.split(r"[,\n]", f"{a or ''},{b or ''}"):
        if w.strip():
            out.setdefault(w.strip().lower(), w.strip())
    return ", ".join(out.values())
