"""Поиск ярких моментов по чату и звуку."""
import re
import wave

import numpy as np

from util import log

LAUGH_WORDS = [
    "kekw", "lul", "lol", "omegalul", "icant", "pepela", "xd", "lmao", "kekl", "kek",
    "ору", "оруу", "не могу", "умер", "умираю", "лол", "кек", "пхпх", "пхах", "ахах", "хаха",
    "хахах", "ахаха", "ыыы", "жесть", "пиздец", "капец", "бля", "что происходит", "аааа",
    ")))", "😂", "🤣", "💀", "😭",
    # смайлики Twitch / 7TV / BTTV, которыми смеются
    "lulw", "xdd", "pepelaugh", "laughge", "giggle", "omegalaughing", "forsenlaughingatyou", "kekwait", "kekfast",
    "lole", "xqcl", "lolw", "dying", "haha",
]
HYPE_WORDS = ["pog", "poggers", "вау", "жесть", "легенда", "имба", "кринж", "сюда", "клип", "clip", "!clip",
              # смайлики восторга и шока
              "pagman", "pagchomp", "wowee", "gigachad", "catjam", "ratjam", "letsgo", "lets go", "monkas", "monkaw",
              "wutface", "omg", "wtf", "wicked", "ez clap", "ezclap", "peepohey", "hypers", "aaaa", "nooo", "sheesh"]
_MASH = re.compile(r"[хзщжъхx]")


def is_laugh(text):
    t = text.lower()
    if any(w in t for w in LAUGH_WORDS):
        return True
    # «ХВХАЗВХАХЗ» — смех клавиатурой: длинное слово, где много х/з/щ/ж
    for tok in re.findall(r"[а-яёa-z]{6,}", t):
        if len(_MASH.findall(tok)) / len(tok) >= 0.35:
            return True
    return False


def is_hype(text):
    t = text.lower()
    return any(w in t for w in HYPE_WORDS) or (len(text) >= 5 and text.isupper())


def loudness_per_second(wav_path):
    """Громкость (дБ) по секундам."""
    with wave.open(wav_path, "rb") as w:
        sr = w.getframerate()
        n = w.getnframes()
        out = []
        while True:
            buf = w.readframes(sr * 600)
            if not buf:
                break
            a = np.frombuffer(buf, dtype=np.int16).astype(np.float32) / 32768.0
            secs = len(a) // sr
            if secs == 0:
                break
            a = a[: secs * sr].reshape(secs, sr)
            rms = np.sqrt((a ** 2).mean(axis=1) + 1e-10)
            out.append(20 * np.log10(rms))
    return np.concatenate(out) if out else np.zeros(int(n / max(sr, 1)))


def _smooth(x, win):
    if win <= 1:
        return x
    k = np.ones(win) / win
    return np.convolve(x, k, mode="same")


def _robust_z(x, block=600):
    """Насколько значение выше «обычного» для этого участка стрима (учитывает, что онлайн меняется)."""
    n = len(x)
    if n == 0:
        return x
    centers, meds, mads = [], [], []
    for s in range(0, n, block // 2):
        seg = x[max(0, s - block // 2): s + block // 2]
        m = np.median(seg)
        centers.append(s)
        meds.append(m)
        mads.append(np.median(np.abs(seg - m)) + 1e-6)
    med = np.interp(np.arange(n), centers, meds)
    mad = np.interp(np.arange(n), centers, mads)
    mad = np.maximum(mad, np.percentile(mad, 25) + 1e-3)
    return (x - med) / (1.4826 * mad)


def find_moments(duration, chat, loud, cfg, count, clip_points=None):
    """Возвращает список пиков: (секунда, оценка, сообщения чата рядом)."""
    n = int(duration) + 1
    lag = float(cfg.get("chat_delay_seconds", 6))
    rate = np.zeros(n)
    laugh = np.zeros(n)
    hype = np.zeros(n)
    for t, _, msg in chat:
        i = int(t - lag)
        if 0 <= i < n:
            rate[i] += 1
            if is_laugh(msg):
                laugh[i] += 1
            elif is_hype(msg):
                hype[i] += 1

    score = np.zeros(n)
    if len(chat) > 50:
        score += 1.0 * np.clip(_robust_z(_smooth(rate, 10)), -3, 12)
        score += 1.6 * np.clip(_robust_z(_smooth(laugh, 10)), -3, 15)
        score += 0.5 * np.clip(_robust_z(_smooth(hype, 10)), -3, 10)
    if len(loud):
        L = np.full(n, np.median(loud))
        L[: min(n, len(loud))] = loud[:n]
        w_loud = 0.6 if len(chat) > 50 else 1.0
        score += w_loud * np.clip(_robust_z(_smooth(L, 3)), -3, 8)

    # клипы зрителей: усиливают момент, только если там и так что-то происходило (чат/звук),
    # сами по себе ролик не создают — чтобы не брать «фигню»
    if clip_points:
        base = score.copy()
        used = 0
        for off, cdur, views in clip_points:
            center = int(off + cdur * 0.6)
            if not (0 <= center < n):
                continue
            lo, hi = max(0, center - 15), min(n, center + 20)
            if base[lo:hi].max(initial=-99) < 2.5 or views < 2:
                continue
            used += 1
            bonus = min(4.0, 1.1 * np.log1p(views))
            idx = np.arange(lo, hi)
            score[lo:hi] += bonus * np.exp(-((idx - center) / 8.0) ** 2)
        log(f"Клипы зрителей учтены: {used} из {len(clip_points)} (остальные — без реакции чата, пропущены)")

    # не берём самое начало и конец стрима
    score[:90] = -99
    score[max(0, n - 30):] = -99

    picks = []
    s = score.copy()
    gap = int(cfg.get("max_clip_seconds", 45)) + 15
    for _ in range(count):
        i = int(np.argmax(s))
        if s[i] <= 0.5:
            break
        picks.append((i, float(score[i])))
        s[max(0, i - gap): i + gap] = -99

    # где реакция затухает: идём вперёд от пика, пока оценка не упадёт ниже 35% пика
    result = []
    for sec, sc in picks:
        thr = max(0.5, sc * 0.35)
        j = sec
        while j < min(n - 1, sec + 25) and score[j] > thr:
            j += 1
        burst_end = j
        near = [(t - lag, nick, msg) for t, nick, msg in chat if sec - 20 <= t - lag <= sec + 25]
        result.append({"peak": sec, "score": sc, "chat": near, "burst_end": burst_end})
    log(f"Нашёл ярких моментов: {len(result)}")
    return result
