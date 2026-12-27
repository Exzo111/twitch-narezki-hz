"""Оценки 👍 и 👎: программа запоминает, из чего сложился каждый оценённый ролик, и понемногу подстраивает отбор под вкус человека.

Файл ratings.json: ключ ролика → {"who": ник, "y": 1 или -1, "f": {признак: значение}, "t": когда}. Признаки — части оценки из story.score_parts.
Оценка живёт отдельно от ролика: удалил плохой ролик — программа всё равно помнит, что он не понравился.
У каждого стримера вкус свой, но пока оценок мало, помогают и оценки других стримеров.
"""
import os
import threading
import time
from collections import Counter

import numpy as np

from util import ROOT, log, read_json, write_json

FILE = os.path.join(ROOT, "ratings.json")
# признак → обычный разброс: чтобы сравнивать разное одной меркой
SPREAD = {"речь": .6, "провалы": .4, "рассказ": .6, "тема": .7, "цельность": .4, "накал": .6, "начало": .5, "конец": .3, "развязка": .4, "скучное": .6,
          "длина": .25, "чат": .7, "смех": .7, "крик": .4, "музыка": .4, "клип": .8, "чужой голос": .9, "лицо": .7}
NEED = 8  # с какой оценки начинаем подстраиваться
_lock = threading.Lock()


def _load():
    d = read_json(FILE, None)
    return {k: v for k, v in d.items() if isinstance(v, dict)} if isinstance(d, dict) else {}


def key(proj):
    """Ролик узнаём по стриму и месту в нём, а не по файлу: папку могли удалить или переименовать."""
    return f"{proj.get('stream') or ''}|{int(float(proj.get('peak') or (proj.get('start', 0) + proj.get('end', 0)) / 2) / 5)}"


def _features(proj):
    """Из чего сложилась оценка ролика. У старых роликов этого не записано — считаем по их тексту."""
    if proj.get("parts"):
        return {k: round(float(v), 3) for k, v in proj["parts"].items() if k in SPREAD}
    import story
    ph = story.phrases(proj.get("words") or [])
    ids = [i for i, p in enumerate(ph) if p["end"] > proj["start"] + .5 and p["start"] < proj["end"] - .5]
    if not ids:
        return {}
    p = story.score_parts(ph, ids[0], ids[-1], Counter(w for x in ph for w in set(x["stems"])), len(ph) * 12, lambda a, b: (0, 0, 0, 0))
    return {k: round(float(v), 3) for k, v in p.items() if k in SPREAD and k not in ("чат", "смех", "крик", "музыка")}


def rate(proj, who, y):
    """y: 1 — нравится, -1 — нет, 0 — убрать оценку. Возвращает, сколько теперь оценок у этого стримера."""
    with _lock:
        d = _load()
        k = key(proj)
        if y:
            d[k] = {"who": who or "", "y": 1 if y > 0 else -1, "f": _features(proj), "t": int(time.time())}
        else:
            d.pop(k, None)
        write_json(FILE, d)
        return stats(who, d)


def stats(who, d=None):
    d = _load() if d is None else d
    n = [v["y"] for v in d.values() if v.get("who") == (who or "")]
    return {"up": n.count(1), "down": n.count(-1), "need": NEED, "on": _ready(n)}


def _ready(n):
    return len(n) >= NEED and min(n.count(1), n.count(-1)) >= 2


def model(who):
    """Поправки к признакам или None, если оценок мало: {"w": {признак: вес}, "m": {признак: среднее}, "n": сколько оценок}."""
    try:
        rows = [(v["f"], v["y"], 1.0 if v.get("who") == (who or "") else .3) for v in _load().values() if v.get("f") and v.get("y") in (1, -1)]
    except (AttributeError, KeyError, TypeError):
        log("Оценки роликов не прочитались — отбираю без них")
        return None
    if not _ready([y for _, y, _ in rows]):
        return None
    ks = list(SPREAD)
    W = np.array([w for _, _, w in rows])
    known = np.array([[k in f for k in ks] for f, _, _ in rows], float)
    X = np.array([[float(f.get(k, 0)) / SPREAD[k] for k in ks] for f, _, _ in rows])
    m = (X * known * W[:, None]).sum(0) / np.maximum((known * W[:, None]).sum(0), 1e-9)
    X = np.where(known > 0, np.clip(X - m, -3, 3), 0)  # чего у ролика не записано — считаем обычным
    y = np.array([y for _, y, _ in rows], float)
    y -= (y * W).sum() / W.sum()  # важно, чем хорошие отличаются от плохих, а не сколько тех и других
    d = np.linalg.solve((X * W[:, None]).T @ X + 8 * np.eye(len(ks)), (X * W[:, None]).T @ y)
    return {"w": dict(zip(ks, d)), "m": dict(zip(ks, m)), "n": float(W.sum())}


def bonus(m, parts):
    """Насколько ролик с такими признаками во вкусе человека: от -3 до 3. Чем больше оценок, тем смелее."""
    if not m:
        return 0.0
    v = sum(w * float(np.clip(parts.get(k, 0) / SPREAD[k] - m["m"][k], -3, 3)) for k, w in m["w"].items())
    return float(np.clip(9.0 * v * m["n"] / (m["n"] + 12), -3, 3))


def of(proj):
    """Какая оценка стоит у ролика: 1, -1 или 0."""
    return int((_load().get(key(proj)) or {}).get("y", 0))


def all_marks():
    """{ключ: оценка} — чтобы не читать файл на каждый ролик в списке."""
    return {k: int(v.get("y", 0)) for k, v in _load().items() if isinstance(v, dict)}
