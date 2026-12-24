"""Поиск ярких моментов по чату и звуку."""
import hashlib
import re
import uuid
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


# что в чате НЕ говорит о ярком моменте
_HI = re.compile(r"^(при+в(ет\w*|ки|а)?|пр[еи]в\w*|прифк?и?|приф|пр|ку|куку|хай|хаюшки|здаро\w*|здоро[вф]\w*|здра\w*|дарова?|драсте|салам\w*|hi|hello|hey|heyguys|qq|доброе|добрый)$")
_BYE = re.compile(r"^(бб|бай|бб?ай|поки|пока|покасик\w*|покед\w*|пака|пк|спок\w*|bye|bb|gn|прощай\w*)$")
_BYE2 = re.compile(r"(до завтра|до свидан|до встреч|спокойной ноч|доброй ноч|сладких снов|хорошего вечера|удачи всем)")
_LAG = re.compile(r"^([фf]+5?|завис\w*|лага\w*|лаг|фриз\w*|обнов\w*|звука?)$")
_VOTE = re.compile(r"^([+\-\d.,!? ]+|да+|не+т?|м+|ок|ага|го)$")
_BOT = re.compile(r"(https?:|t\.me|discord\.gg|www\.|\| @|^!|→|добро пожаловать|новая категория|opened a chest|последовател)", re.I)
_BOTS = {"moobot", "nightbot", "streamelements", "streamlabs", "fossabot", "wizebot", "stay_hydrated_bot", "donationalerts_"}
_WOW = re.compile(r"^(w{2,}|мясо|имба|газ|ого|ура|вау|ахуеть|охуеть|ебать|еба|пиздец|нихуя|жесть|топ|кайф|ема|омг)$")


def kind(text, nick=""):
    """О чём сообщение: laugh, wow, talk — реакция; hi, bye, lag, vote, bot — шум, который не делает момент ярким."""
    t = re.sub(r"[\U000e0000-\U000e007f\ufe0f\u200d]", "", text).strip().lower()
    if _BOT.search(t) or nick.lower() in _BOTS:
        return "bot"
    toks = [re.sub(r"(.)\1+", r"\1", w) if not re.fullmatch(r"(w+|[фf]+|б+|b+|q+|[х]+)", w) else w for w in re.findall(r"[a-zа-яё0-9_]+", re.sub(r"@\w+", "", t))]
    toks = ["бб" if re.fullmatch(r"б{2,}", w) else "qq" if re.fullmatch(r"q{2,}", w) else w for w in toks]
    if _BYE2.search(t) or (toks and len(toks) <= 5 and any(_BYE.match(w) for w in toks) and not re.search(r"пока (что|не|я|ты|он)\b", t)):
        return "bye"
    if toks and len(toks) <= 6 and any(_HI.match(w) for w in toks[:3]):
        return "hi"
    if toks and len(toks) <= 2 and _LAG.match(toks[0]):
        return "lag"
    if _VOTE.match(t):
        return "vote"
    if is_laugh(t):
        return "laugh"
    if any(_WOW.match(w) for w in toks) or is_hype(text):
        return "wow"
    return "talk"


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


def _surprise(x, win=8, block=600):
    """Насколько сообщений за win секунд больше обычного для этого места стрима. Счёт по Пуассону: в тихом чате две случайные
    реплики ничего не значат, а в шумном нужен настоящий всплеск."""
    k = np.convolve(x, np.ones(win), mode="same")
    size = min(block, max(1, len(x)))
    base = np.convolve(x, np.ones(size), mode="same") / np.maximum(1, np.convolve(np.ones(len(x)), np.ones(size), mode="same")) * win
    return (k - base) / np.sqrt(base + 1.5)


def _edges(n, hi, bye, total):
    """Где кончается приветствие и начинается прощание: (секунда, секунда)."""
    win = np.ones(60)
    s_hi, s_bye, s_all = (np.convolve(v, win, mode="same") for v in (hi, bye, total))
    a, b = 90, max(0, n - 30)
    # приветствие — сплошной участок с самого начала; гость, с которым здороваются позже, сюда не относится
    end = 150
    for i in range(min(n // 6, 480)):
        if s_hi[i] >= 4 and s_hi[i] > .22 * s_all[i]:
            if i - end > 45:
                break
            end = max(end, i)
    if end > 150:
        a = max(a, end)
    # прощание — последний сплошной участок «пока»: перерывы до 2 минут не считаем
    tail = max(n - 1200, n - n // 6, 0)
    early = np.nonzero((s_bye[tail:] >= 4) & (s_bye[tail:] > .15 * s_all[tail:]))[0]
    if len(early) and early[-1] + tail > n - 420:
        k = len(early) - 1
        while k > 0 and early[k] - early[k - 1] <= 120:
            k -= 1
        b = min(b, tail + int(early[k]) - 5)
    return a, b


WEIGHTS = [("laugh", 2.5, 20), ("all", .4, 20), ("wow", .6, 20)]  # что считаем, вес, за сколько секунд


def _reaction(duration, chat, loud, cfg):
    """Оценка реакции по секундам (чат и громкость) и где кончается приветствие и начинается прощание."""
    n = int(duration) + 1
    lag = float(cfg.get("chat_delay_seconds", 6))
    K = {k: np.zeros(n) for k in ("laugh", "wow", "talk", "hi", "bye", "lag", "vote", "bot")}
    last = {}
    for t, nick, msg in sorted(chat, key=lambda m: m[0]):
        i = int(t - lag)
        if 0 <= i < n:
            k = kind(msg, nick)
            # один человек, который строчит подряд, — это не весь чат
            K[k][i] += 1 if t - last.get((nick, k), -99) > 10 else .2
            last[(nick, k)] = t
    total = sum(K.values()) - K["bot"]

    score = np.zeros(n)
    if len(chat) > 50:
        # веса подобраны по клипам зрителей на 11 стримах: их вырезают там, где чат смеётся; просто поток сообщений почти ничего не значит
        for k, w, win in WEIGHTS:
            x = K["talk"] + K["laugh"] + K["wow"] + .3 * K["vote"] if k == "all" else K[k]
            score += w * np.clip(_surprise(x, win), -3, 12)
        # все здороваются, прощаются или жалуются на лаги — сколько бы ни писали, это не момент
        near = np.ones(16)
        noise = np.convolve(K["hi"] + K["bye"] + K["lag"], near, mode="same") / np.maximum(1, np.convolve(total, near, mode="same"))
        score *= np.where(score > 0, np.clip(1.15 - 1.8 * noise, 0, 1), 1)
    if len(loud):
        L = np.full(n, np.median(loud))
        L[: min(n, len(loud))] = loud[:n]
        w_loud = 0.6 if len(chat) > 50 else 1.0
        score += w_loud * np.clip(_robust_z(_smooth(L, 3)), -3, 8)

    a, b = _edges(n, K["hi"], K["bye"], total) if len(chat) > 50 else (90, max(0, n - 30))
    sharp = _surprise(2 * K["laugh"] + K["wow"] + .4 * K["talk"], 7) if len(chat) > 50 else None
    return score, sharp, a, b, n


VARIETY = {"off": 0.0, "some": 1.0, "max": 2.0}  # «Свои моменты»: насколько выбор у разных людей расходится


def taste(cfg, stream, duration):
    """Личная поправка к оценке по секундам: из одного стрима у разных людей выходят разные ролики, а у одного и того же — те же самые.
    None — всем одинаково, только самые лучшие."""
    sd = VARIETY.get(cfg.get("variety", "some"), 1.0)
    if not sd:
        return None
    # свой номер лежит в настройках; номер компьютера добавляем на случай, если папку с программой скопировали другу целиком
    key = f"{cfg.get('pick_seed') or ''}|{uuid.getnode()}|{stream}"
    r = np.random.default_rng(int(hashlib.sha256(key.encode()).hexdigest()[:15], 16))
    grid = np.arange(0, duration + 180, 60)
    return np.interp(np.arange(int(duration) + 1), grid, r.normal(0, 1, len(grid))) * sd


def find_moments(duration, chat, loud, cfg, count, clip_points=None, taste=None):
    """Возвращает список пиков: (секунда, оценка, сообщения чата рядом)."""
    lag = float(cfg.get("chat_delay_seconds", 6))
    score, sharp, a, b, n = _reaction(duration, chat, loud, cfg)

    # клипы зрителей: усиливают момент, только если там и так что-то происходило (чат/звук),
    # сами по себе ролик не создают — чтобы не брать «фигню»
    if clip_points:
        base, extra = score.copy(), np.zeros(n)
        used = 0
        for off, _, views in clip_points:
            # отметка клипа — когда зритель нажал «Создать клип»; само событие было до неё
            lo, hi = max(0, int(off) - 30), min(n, int(off) + 4)
            if hi - lo < 5 or base[lo:hi].max() < 1.5:
                continue
            used += 1
            center = lo + int(np.argmax(base[lo:hi]))
            idx = np.arange(max(0, center - 20), min(n, center + 21))
            extra[idx] += (1.5 + min(4.0, 1.1 * np.log1p(views))) * np.exp(-((idx - center) / 8.0) ** 2)
        score += np.minimum(extra, 9)
        log(f"Клипы зрителей учтены: {used} из {len(clip_points)} (остальные — без реакции чата, пропущены)")

    if taste is not None:
        k = min(n, len(taste))
        score[:k] *= np.where(score[:k] > 0, np.exp(.4 * taste[:k]), 1)

    # не берём приветствие в начале и прощание в конце
    score[:a] = -99
    score[b:] = -99
    if a > 90 or b < n - 30:
        log(f"Приветствие и прощание пропускаю: беру моменты с {a // 60}:{a % 60:02d} до {b // 3600}:{b % 3600 // 60:02d}:{b % 60:02d}")

    if sharp is None:
        sharp = score
    picks = []
    s = score.copy()
    gap = int(cfg.get("max_clip_seconds", 45)) + 15
    for _ in range(count):
        i = int(np.argmax(s))
        if s[i] <= 0.5:
            break
        # окно оценки широкое, поэтому точное место — где реакция внутри него самая плотная
        lo, hi = max(0, i - 8), min(n, i + 9)
        k = lo + int(np.argmax(np.where(score[lo:hi] > -50, sharp[lo:hi], -99)))
        picks.append((k, float(score[i])))
        s[max(0, k - gap): k + gap] = -99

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
