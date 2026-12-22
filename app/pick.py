"""Выбор точных границ клипа: по фразам (без ИИ) или с помощью Claude (если есть API-ключ)."""
import json
import re

import ai
from util import log

PRE = 32   # сколько секунд до пика смотрим
PRE_STORY = 48  # если включены части — смотрим дальше назад, чтобы поймать историю целиком
POST = 30  # и после (с запасом, чтобы реакция успела доиграть)


def sentences(words):
    out, cur = [], []
    for i, w in enumerate(words):
        if cur and w["start"] - cur[-1]["end"] > 0.7:
            out.append(cur)
            cur = []
        cur.append(w)
        if re.search(r"[.!?…]$", w["text"]):
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return [{"start": s[0]["start"], "end": s[-1]["end"], "text": " ".join(x["text"] for x in s)} for s in out]


def _end_after(words, w, pad):
    """Конец ролика после слова w: с запасом pad, но не заезжая на следующее слово."""
    nxt = min((x["start"] for x in words if x["start"] >= w["end"] - .01 and x is not w), default=None)
    e = w["end"] + pad
    return e if nxt is None else max(w["end"], min(e, nxt - .06))


def natural_end(words, min_end, limit, pad):
    """Первая точка после min_end, где стример договорил: конец фразы + пауза. Говорит без остановки — самая заметная пауза до limit.
    Никогда не обрывает на полуслове и не цепляет начало следующей фразы."""
    after = sorted((w for w in words if w["end"] > min_end and w["end"] <= limit), key=lambda w: w["start"])
    if not after:
        return start_at(words, min(min_end + pad, limit), False)
    best, top = after[-1], -1.0
    for i, w in enumerate(after):
        nxt = min((x["start"] for x in words if x["start"] >= w["end"] - .01 and x is not w), default=None)
        gap = (nxt - w["end"]) if nxt is not None else 99
        sentence_end = bool(re.search(r"[.!?…]$", w["text"]))
        if gap >= 1.2 or (sentence_end and gap >= 0.6):
            return min(_end_after(words, w, pad), limit)
        q = min(gap, 1.2) + (.5 if sentence_end else .15 if w["text"].endswith(",") else 0)
        if q > top:
            best, top = w, q
    return min(_end_after(words, best, pad), limit)


def start_at(words, t, forward=True):
    """Граница t не должна резать слово: попала внутрь — двигаем к его началу (forward — для старта: к началу следующего слова, если до него ближе)."""
    for w in words:
        if w["start"] < t < w["end"]:
            if forward and w["end"] - t < t - w["start"]:
                nxt = min((x["start"] for x in words if x["start"] >= w["end"] - .01), default=w["end"])
                return nxt if nxt - t < 1 else w["end"]
            return w["start"] if forward else w["end"] if w["end"] - t < .6 else w["start"]
    return t


def lead_in(words, start):
    """Чуть-чуть воздуха перед первым словом, но без хвоста предыдущего."""
    prev = max((w["end"] for w in words if w["end"] <= start + .05), default=0.0)
    return max(0.0, min(start, max(start - .15, prev + .02)))


def auto_bounds(peak, words, cfg, burst_end=None, allow_story=False):
    mn, mx = cfg["min_clip_seconds"], cfg["max_clip_seconds"]
    pad = float(cfg.get("end_padding_seconds", 1.5))
    sents = sentences(words)
    desired = peak - 18
    starts = [s["start"] for s in sents if peak - 30 <= s["start"] <= peak - 6]
    start = min(starts, key=lambda x: abs(x - desired)) if starts else desired
    # конец не раньше, чем чат/звук успокоились, и не на полуслове
    min_end = max(peak + 4, (burst_end or peak) - 2)
    end = natural_end(words, min_end, peak + POST, pad)
    # история: стример говорит без длинных пауз с самого начала — берём её целиком (потом поделим на части)
    if allow_story and cfg.get("parts_enabled", True) and words:
        ws = sorted(words, key=lambda w: w["start"])
        story = None
        for i in range(len(ws) - 1, -1, -1):
            w = ws[i]
            if w["start"] > peak:
                continue
            if i > 0 and w["start"] - ws[i - 1]["end"] > 1.6:
                story = w["start"]
                break
            story = w["start"]
        if story is not None and end - story > mx * 1.15:
            start = max(story, end - 2 * mx)
            return lead_in(words, start_at(words, start)), end
    if end - start > mx:
        later = [s for s in starts if end - s <= mx]
        start = later[0] if later else start_at(words, end - mx)
    if end - start < mn:
        start = start_at(words, max(0.0, end - mn))
    return lead_in(words, start_at(words, start)), end


def ai_bounds(cands, cfg):
    """Нейросеть выбирает лучшие моменты и точные границы. Возвращает {индекс: (start, end, оценка, почему)}."""
    parts = []
    for i, c in enumerate(cands):
        w0 = c["win_start"]
        lines = [f"[{s['start'] - w0:.1f}-{s['end'] - w0:.1f}] {s['text']}" for s in sentences(c["words"])]
        chat = [f"[{t - w0:.1f}] {nick}: {msg}" for t, nick, msg in c["chat"][:40]]
        parts.append(f"### Момент {i}\nРечь стримера:\n" + ("\n".join(lines) or "(речи нет)") +
                     "\nЧат (время уже сдвинуто на задержку):\n" + ("\n".join(chat) or "(нет)"))
    prompt = (
        "Ты монтажёр TikTok-клипов с русскоязычного Twitch-стримера (IRL и общение с чатом). "
        "Ниже кандидаты: расшифровка речи с секундами и реакция чата. "
        f"Для каждого реши, получится ли цепляющий клип {cfg['min_clip_seconds']}-{cfg['max_clip_seconds']} секунд: "
        "смешно, кринжово, неожиданно, яркая реакция, сильная фраза. Начало — сразу с сути, без раскачки, "
        "но так, чтобы был понятен контекст. Конец — только когда реакция полностью доиграла (смех, ответ собеседника, итоговая фраза), не обрывай на полуслове и не обрезай слишком рано; лучше на 2 секунды позже, чем раньше. "
        + (f"Если это цельная история, которая не влезает в {cfg['max_clip_seconds']} сек, можно взять до "
           f"{cfg['max_clip_seconds'] * 2} секунд — её поделят на части. " if cfg.get("parts_enabled", True) else "") +
        "Ответь ТОЛЬКО JSON-массивом вида "
        '[{"id": 0, "score": 1-10, "start": секунда, "end": секунда, "why": "коротко"}] '
        "для всех моментов; start/end в секундах того же отсчёта, что в расшифровке.\n\n" + "\n\n".join(parts)
    )
    data = ai.find_json(ai.ask(cfg, prompt)) or []
    res = {}
    for d in data:
        try:
            i = int(d["id"])
            c = cands[i]
            s = c["win_start"] + float(d["start"])
            e = c["win_start"] + float(d["end"])
            if i < 0 or e - s < cfg["min_clip_seconds"] * 0.7:
                continue
            e = natural_end(c["words"], e - 0.5, min(c["win_start"] + PRE_STORY + POST, e + 6), float(cfg.get("end_padding_seconds", 1.5)))
            res[i] = (lead_in(c["words"], start_at(c["words"], s)), e, float(d.get("score", 5)), str(d.get("why") or ""))
        except Exception:
            continue
    log(f"{ai.name(cfg)}: оценено моментов {len(res)} из {len(cands)}")
    return res


def choose(cands, cfg):
    """Финальный список клипов: [{'start','end','words','why'}]."""
    want = int(cfg["clips_per_stream"])
    chosen = []
    if ai.active(cfg):
        try:
            ranked = sorted(ai_bounds(cands, cfg).items(), key=lambda kv: -kv[1][2])
            for i, (s, e, sc, why) in ranked:
                if sc < 4 or len(chosen) >= want:
                    continue
                limit = cfg["max_clip_seconds"] * (2 if cfg.get("parts_enabled", True) else 1)
                s = s if e - s <= limit else lead_in(cands[i]["words"], start_at(cands[i]["words"], e - limit))  # длинно — режем начало, а не концовку
                chosen.append({"start": s, "end": e, "words": cands[i]["words"], "why": why, "score": sc,
                               "peak": cands[i]["peak"]})
        except Exception as ex:
            log(f"{ai.name(cfg)} не помогла ({str(ex)[:200]}) — выбираю сам по чату и звуку")
            chosen = []
    if not chosen:
        stories = 0
        for c in sorted(cands, key=lambda c: -c["score"])[:want]:
            s, e = auto_bounds(c["peak"], c["words"], cfg, c.get("burst_end"), allow_story=stories < 1)
            if e - s > cfg["max_clip_seconds"] * 1.1:
                stories += 1  # без ИИ — не больше одной истории частями на стрим
            chosen.append({"start": s, "end": e, "words": c["words"], "why": "", "score": c["score"],
                           "peak": c["peak"]})
    chosen.sort(key=lambda c: c["start"])
    return chosen


def split_parts(chosen, cfg):
    """Длинные моменты (истории) делим на части не длиннее максимума — по паузам между фразами."""
    mx = cfg["max_clip_seconds"]
    mn = cfg["min_clip_seconds"]
    out = []
    for c in chosen:
        L = c["end"] - c["start"]
        if not cfg.get("parts_enabled", True) or L <= mx * 1.1:
            out.append(c)
            continue
        n = int(-(-L // mx))
        sents = sentences([w for w in c["words"] if c["start"] <= w["start"] <= c["end"]])
        cuts = []
        for k in range(1, n):
            target = c["start"] + L * k / n
            ends = [s["end"] for s in sents if c["start"] + mn < s["end"] < c["end"] - mn]
            if ends:  # между фразами: пауза делится пополам, следующее слово не задеваем
                e = min(ends, key=lambda x: abs(x - target))
                nxt = min((w["start"] for w in c["words"] if w["start"] >= e - .01), default=e + .5)
                cuts.append(min(e + 0.25, (e + max(e, nxt)) / 2))
            else:
                cuts.append(start_at(c["words"], target))
        bounds = [c["start"]] + sorted(set(cuts)) + [c["end"]]
        n = len(bounds) - 1
        for k in range(n):
            part = dict(c, start=bounds[k], end=bounds[k + 1], part=[k + 1, n])
            if k > 0:
                part["peak"] = None  # хук — только в первой части
            out.append(part)
        log(f"Длинная история ({L:.0f} сек) поделена на {n} части")
    return out
