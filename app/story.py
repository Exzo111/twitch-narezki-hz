"""Умный отбор: программа слушает весь стрим и сама находит куски, понятные тому, кто стрим не смотрел.

Чат часто молчит как раз тогда, когда стример рассказывает самое интересное, поэтому оцениваем не только реакцию, но и саму речь.
Перебираем все отрезки «от начала фразы до конца фразы» нужной длины и каждому ставим оценку (score_parts).
"""
import math
import re
from collections import Counter

import numpy as np

import pick
import swears

_W = re.compile(r"[a-zа-яё0-9-]+", re.I)
# слова-связки: сами по себе ни о чём не говорят
_STOP = set("""это этот эта эти этого этой этом этому тот того той тому том такой такая такое такие так там тут здесь туда сюда когда тогда потом сейчас щас теперь
просто типа вообще короче реально очень самый самая самое был была было были быть есть нету будет буду будут меня мне мной тебя тебе тобой него нему ней
нее неё них ним ними нас нам нами вас вам вами себя себе свой свою свои моя мой мое моё мои твой твоя твои ваш ваша который которая которые которое потому почему
что чтобы чего чему чем кто кого кому где куда как какой какая какие какое или если даже уже еще ещё только надо нужно можно хочу хочет давай давайте ладно
окей хорошо спасибо пожалуйста может могу можешь знаю знаешь понимаю понимаешь думаю говорю говорит сказал сказала один одна одно два три раз все всё всех
весь вся всю всем ничего нихуя нахуй блять бля блядь сука пиздец хуй хуйня ебать нибудь либо тоже также через после перед между чтоли кстати честно
ребят ребята ребята пацаны чат чатик ага угу ну да нет не ни же бы ли""".split())
_STORY = re.compile(r"\b(короче|прикинь\w*|представь\w*|однажды|как[- ]то раз|помню|помните|расскаж\w*|рассказ\w*|истори\w+|была (?:такая )?ситуаци\w+|случай|"
                    r"в итоге|оказ(?:алось|ывается|ался|алась)|внезапно|вдруг|и тут|и что вы думаете|знаете,? (?:что|как|почему)|угадай\w*|"
                    r"(?:он|она|я|они|мы) так(?:ой|ая|ие)|говорит|говорю|думаю|приход\w+|приезж\w+|звон\w+|пришл\w+|подош\w+|подходи\w*|сижу|захожу|иду)\b", re.I)
_PAST = re.compile(r"\b[а-яё]{2,}(?:ала|яла|ила|ела|ула|ыла|ал|ял|ил|ел|ул|ыл|али|или|ели|ыли|ула|лся|лась|лись|шёл|шел|шла|шли|нул|нула)\b", re.I)
_HOOK = re.compile(r"\b(короче|знаете|прикинь\w*|представь\w*|помню|расскаж\w*|истори\w+|план|почему|зачем|кто|что за|как(?:ой|ая|ие)|сам(?:ый|ая|ое|ые)|"
                   r"никогда|ни разу|впервые|первый раз|никто|ненавижу|обожаю|боюсь|правда|секрет|честно|слышь|слушай\w*|смотри\w*|не поверишь|стой|опасн\w+)\b|\?", re.I)
# то, на что люди останавливаются: опасность, ссоры, деньги, стыд, тело, отношения, известность
_HEAT = re.compile(r"\b(взорв\w*|взрыв\w*|горе[лт]\w*|сгоре\w*|пожар\w*|слома\w*|ломает\w*|упа[лд]\w*|умер\w*|умира\w*|убил\w*|убь\w*|убива\w*|кров\w*|полици\w*|мент\w*|"
                   r"тюрьм\w*|арест\w*|драк\w*|дра[лт]\w*|бил[аи]?|избил\w*|удар\w*|поссор\w*|ссор\w*|конфликт\w*|скандал\w*|послал\w*|украл\w*|своровал\w*|обман\w*|развел\w*|"
                   r"измен[ияе]\w*|расста\w*|бывш\w+|целова\w*|влюб\w*|свидани\w*|девушк\w*|парен\w*|секс\w*|голы[йе]|голая|трус(?:ы|ов|ах|еля)|"
                   r"воня\w*|вонь|говн\w*|(?:об|по|на|за)?сра[лт]\w*|срет|срёт|погадил\w*|какаш\w*|блева\w*|рыга\w*|пук\w*|перн\w*|тошн\w*|"
                   r"пьян\w*|алкаш\w*|бомж\w*|кредит\w*|ипотек\w*|бух(?:ой|ал|ая|ать)\w*|трезв\w*|наркот\w*|опасн\w*|страшн\w*|страх\w*|боял\w*|боюсь|ужас\w*|кошмар\w*|жутк\w*|стрёмн\w*|стремн\w*|"
                   r"стыд\w*|позор\w*|кринж\w*|ненави\w*|бесит|бесят|миллион\w*|тысяч\w*|деньг\w*|рубл\w*|доллар\w*|бесплатн\w*|дорог(?:ой|ая|ую|ие)|"
                   r"отказа\w*|отмен\w*|запрет\w*|забан\w*|уволи\w*|выгна\w*|потеря\w*|заблуди\w*|застря\w*|спас\w*|больниц\w*|скор(?:ая|ую)|врач\w*|"
                   r"шок\w*|безум\w*|тупо[йе]|тупая|дебил\w*|идиот\w*|урод\w*|корова|крыс\w*|плак\w*|пла[чк]\w*|ору|орал\w*|крич\w*|смешн\w*|мертв\w*|мёртв\w*)\b", re.I)
_DULL = re.compile(r"\b(спасибо (?:большое|за|тебе|вам)|благодарю|за (?:подписку|фоллоу|фолоу|сабку|донат|рейд|битсы)|подпи(?:шитесь|сывайтесь)|приветик\w*|привет|всем пока|"
                   r"на следующ\w+ стрим\w*|(?:будем|давайте|хочу|хотите|пойд[её]м) (?:\S+ ){0,3}(?:играть|поиграть|посмотреть|смотреть)|посоветуй\w*|поиграй\w*|удачного стрима|в чатик\w*|как в это играть|"
                   r"как (?:у вас )?дела|(?:напишите|пишите|поставьте|ставьте)(?: в чат\w*)?|в чате|меня слышно|слышно меня|видно меня|секунд(?:у|очку)|подожди\w*|сейчас включу|щас включу|загружа\w*|лага\w*|завис\w*|"
                   r"pre-?save|ссылк\w*|телеграм\w*|тгш\w*|субтитры|продолжение следует)\b", re.I)
_TURN = re.compile(r"\b(в итоге|оказ(?:алось|ывается)|и что вы думаете|и тут|вдруг|внезапно|просто взял[аи]?|а он[аи]? (?:просто|такой|такая|взял)|лома(?:ется|лся|лась)|слома\w*|"
                   r"взр[ыо]в\w*|прикиньте|не поверите|я в шоке|это (?:был )?(?:полный |ебаный )?(?:пиздец|ужас|позор)|вот (?:так вот )?и вс[её]|дур[аы]|идиот\w*)\b", re.I)
_ME = re.compile(r"\b(я|меня|мне|мной|мой|моя|моё|мое|мои|мою|моего|моей)\b", re.I)
_BADSTART = re.compile(r"^\W*(и|а|но|да|или|который|которая|которые|потому|чтобы|что|то есть|ага|угу|нет|также|тоже|либо)\b", re.I)


def _stems(text):
    return [w[:5] for w in _W.findall(text.lower().replace("ё", "е")) if len(w) >= 4 and w not in _STOP and not w.isdigit()]


def _sat(x, top):
    return min(1.0, max(0.0, x / top))


def phrases(words):
    """Фразы с готовыми признаками. Короткие обрывки без паузы приклеиваем к соседу: «Да. Нет. Ну вот» — не границы ролика."""
    out = []
    for s in pick.sentences(words):
        if out and s["start"] - out[-1]["end"] < .35 and (len(s["text"].split()) < 3 or len(out[-1]["text"].split()) < 3) and s["end"] - out[-1]["start"] < 9:
            out[-1] = {"start": out[-1]["start"], "end": s["end"], "text": out[-1]["text"] + " " + s["text"]}
        else:
            out.append(dict(s))
    for q in out:
        t = q["text"]
        ws = t.split()
        q.update(n=len(ws), stems=_stems(t), story=len(_STORY.findall(t)), past=len(_PAST.findall(t)), heat=[m[:5].lower() for m in _HEAT.findall(t)],
                 swear=sum(swears.is_swear(w) for w in ws), dull=len(_DULL.findall(t)), me=len(_ME.findall(t)), excl=t.count("!"), ask=t.count("?"),
                 hook=bool(_HOOK.search(t)), bad=bool(_BADSTART.match(t)))
    return out


def score_parts(ph, i, j, df, total, react):
    """Оценка отрезка фраз i..j: из чего сложилась. react(a, b) → (чат, смех, крик, музыка) от 0 до 1.
    Если у фраз есть "mine" (голос самого стримера, 0..1), чужие разговоры — видео, шоу, игра — рассказом стримера не считаются."""
    q = ph[i:j + 1]
    s, e = q[0]["start"], q[-1]["end"]
    dur = max(1.0, e - s)
    n = sum(x["n"] for x in q)
    p = {}
    # связная речь: слов достаточно, фразы полные, без долгих провалов
    p["речь"] = 1.5 * _sat(n / dur, 2.2) + 1.4 * _sat(n / len(q) - 2, 6)
    hole = sum(max(0.0, b["start"] - a["end"] - 1.5) for a, b in zip(q, q[1:]))
    p["провалы"] = -1.8 * _sat(hole / dur, .5)
    # рассказ: что было, кто что сказал, чем кончилось
    p["рассказ"] = 1.3 * _sat(sum(x["story"] for x in q) / dur * 30, 4) + .9 * _sat(sum(x["past"] for x in q) / dur * 30, 5) + .5 * _sat(sum(x["me"] for x in q) / dur * 30, 5)
    # об одном и том же: слово, редкое для стрима, звучит несколько раз подряд
    c = Counter(w for x in q for w in set(x["stems"]))
    rep = sorted((((min(k, 5) - 1) * _sat(math.log(total / (df[w] + 1)), 4.5), w) for w, k in c.items() if k >= 2 and df[w] <= max(6, 3 * k)), reverse=True)
    p["тема"] = 2.7 * _sat(sum(r for r, _ in rep[:3]), 5)
    # тема вошла целиком: её слова не остались за краями ролика, и звучит она от начала до конца, а не в одном углу
    if rep:
        inside = outside = wide = 0.0
        a = i
        while a > 0 and s - ph[a - 1]["end"] < 40:
            a -= 1
        z = j
        while z + 1 < len(ph) and ph[z + 1]["start"] - e < 40:
            z += 1
        near = Counter(w for x in ph[a:i] + ph[j + 1:z + 1] for w in set(x["stems"]))
        for r, w in rep[:3]:
            inside += r
            outside += r * min(1.0, near[w] / c[w])
            at = [x["start"] for x in q if w in x["stems"]]
            wide += r * min(1.0, (at[-1] - at[0]) / dur / .6)
        p["цельность"] = 1.4 * _sat(inside, 3) * (1 - outside / inside) * (.4 + .6 * wide / inside)
    # цепляющие слова: важнее разные, чем один и тот же мат
    heat = len({h for x in q for h in x["heat"]})
    p["накал"] = 1.7 * _sat(heat / math.sqrt(dur / 30), 4) + .5 * _sat(sum(x["swear"] for x in q) / dur * 30, 4) + .5 * _sat(sum(x["excl"] + .5 * x["ask"] for x in q) / dur * 30, 5)
    # первые секунды решают, смотреть ли дальше
    head = [x for x in q if x["start"] - s < 5][:3]
    p["начало"] = .6 * any(x["hook"] for x in head) + .4 * any(x["heat"] for x in head) - .6 * q[0]["bad"] - .8 * any(x["dull"] for x in head)
    gap = s - ph[i - 1]["end"] if i else 9
    p["начало"] += .4 * _sat(gap - .3, 1.2)
    # конец: договорил, пауза или реакция
    after = ph[j + 1]["start"] - e if j + 1 < len(ph) else 9
    last = q[-2:]
    p["конец"] = .5 * _sat(after - .3, 1.2) + .3 * any(x["heat"] or x["swear"] or x["excl"] for x in last) + .3 * bool(re.search(r"[.!?…]$", q[-1]["text"]))
    # развязка: поворот во второй половине рассказа
    if any(_TURN.search(x["text"]) for x in q if x["end"] > s + dur * .5):
        p["развязка"] = .4 + .5 * _sat(sum(x["story"] + x["past"] for x in q) / dur * 30, 6)
    p["скучное"] = -2.8 * _sat(sum(x["dull"] for x in q) / dur * 30, 2.5)
    # Whisper зациклился или поёт песня: одни и те же слова по кругу
    allw = [w.lower() for x in q for w in x["text"].split()]
    if len(allw) > 15 and len(set(allw)) / len(allw) < .42:
        p["повторы"] = -3
    # обрывок в 15 секунд редко успевает что-то рассказать
    p["длина"] = .8 * _sat(dur - 14, 22)
    if "mine" in q[0]:
        own = sum(x["mine"] * x["n"] for x in q) / max(1, n)
        k = .3 + .7 * _sat(own, .45)
        for z in ("рассказ", "тема", "цельность", "накал", "развязка", "начало"):
            if p.get(z, 0) > 0:
                p[z] *= k
        p["чужой голос"] = -3.0 * (1 - _sat(own, .3))
        if own < .6 and any(x["mine"] > .5 for x in q[-2:]):
            p["ответ стримера"] = .8  # видео или гость сказали — стример ответил
    chat, laugh, scream, music = react(s, e)
    p["чат"], p["смех"], p["крик"], p["музыка"] = 2.4 * chat, 2.4 * laugh, 1.2 * scream, -1.8 * _sat(music - .35, .5)
    return p


def reactions(chat_score, sounds, n):
    """Функция react для score_parts: реакция внутри отрезка; чат и смех приходят к концу мысли, поэтому берём ещё пару секунд после."""
    cs = np.zeros(n) if chat_score is None else np.clip(np.asarray(chat_score, float)[:n], 0, None)
    top = max(9.0, float(np.percentile(cs, 99.5))) if len(cs) else 9.0
    s = {k: np.asarray((sounds or {}).get(k, np.zeros(n)), float) for k in ("laugh", "scream", "music")}

    def react(a, b):
        a, b = int(a), int(b)
        g = lambda x, u, v: x[max(0, u): max(u + 1, v)]  # noqa: E731
        ch = g(cs, a + 4, b + 3)
        la, sc, mu = g(s["laugh"], a + 2, b + 3), g(s["scream"], a + 2, b + 2), g(s["music"], a, b)
        return (min(1.0, float(ch.max()) / top) if len(ch) else 0.0,
                min(1.0, .7 * float(la.max()) / .6 + .3 * float((la > .3).sum()) / 4) if len(la) else 0.0,
                min(1.0, float(sc.max()) / .6) if len(sc) else 0.0, float(mu.mean()) if len(mu) else 0.0)
    return react


def find(words, chat_score, sounds, cfg, count, duration, lo=0, hi=None, clip_points=None, _long=False, taste=None, voice=None):
    """Лучшие отрезки стрима: [{"start", "end", "peak", "score", "why", "parts"}], без пересечений."""
    ph = [p for p in phrases(words) if p["start"] >= lo and (hi is None or p["end"] <= hi)]
    if len(ph) < 3:
        return []
    if voice is not None and len(voice):  # чей голос: по секундам 1 — стример, 0 — кто-то ещё, -1 — тишина
        for p in ph:
            v = voice[int(p["start"]):int(p["end"]) + 1]
            v = v[v >= 0]
            p["mine"] = float(v.mean()) if len(v) else 0.0
    mn, mx = float(cfg["min_clip_seconds"]), float(cfg["max_clip_seconds"])
    mn, mx = (mx * 1.25, mx * 1.95) if _long else (min(mn, mx * .8), mx - min(2.0, mx * .05))
    df = Counter(w for p in ph for w in set(p["stems"]))
    react = reactions(chat_score, sounds, int(duration) + 1)
    pts = [(o, v) for o, _, v in clip_points or []]
    best = []
    for i in range(len(ph)):
        top = None
        for j in range(i, len(ph)):
            L = ph[j]["end"] - ph[i]["start"]
            if L > mx:
                break
            if L < mn:
                continue
            p = score_parts(ph, i, j, df, len(ph), react)
            # зрители сами вырезали это место: отметку ставят через 10–25 секунд после события
            v = max((v for o, v in pts if ph[i]["start"] + 5 <= o <= ph[j]["end"] + 25), default=0)
            if v:
                p["клип"] = min(2.5, .9 * math.log1p(v))
            sc = sum(p.values())
            if top is None or sc > top[0]:
                top = (sc, j, p)
        if top:
            best.append((top[0], i, top[1], top[2]))
    if taste is not None:  # у каждого человека свой выбор среди хороших моментов (moments.taste)
        best = [(sc + taste[min(len(taste) - 1, int((ph[i]["start"] + ph[j]["end"]) / 2))], i, j, p) for sc, i, j, p in best]
    best.sort(key=lambda x: -x[0])
    out = []

    def topic(i, j):
        c = Counter(w for x in ph[i:j + 1] for w in set(x["stems"]))
        return {w for w, k in c.items() if k >= 2 and df[w] <= max(8, 3 * k)}

    for sc, i, j, p in best:
        s, e = ph[i]["start"], ph[j]["end"]
        if any(s < o["end"] + 8 and e > o["start"] - 8 for o in out) or pick.talk_factor(words, s, e, duration) < .2:
            continue
        # говорит вообще не стример: таким берём, только если своего не набралось и на половину роликов
        if "mine" in ph[i] and len(out) >= max(3, count // 2) and p.get("чужой голос", 0) < -2.2 and p["чат"] + p["смех"] + p.get("клип", 0) < 3:
            continue
        # одна история — один ролик: соседний кусок про то же самое не берём
        mine = topic(i, j)
        if any(max(o["start"] - e, s - o["end"]) < 90 and len(mine & o["_t"]) >= 2 for o in out):
            continue
        good = sorted((k for k in p if p[k] > 0 and k not in ("речь", "начало", "конец", "длина")), key=lambda k: -p[k])[:2]
        out.append({"start": s, "end": e, "peak": max(s, e - 4), "score": sc, "why": ", ".join(good), "parts": p, "_t": mine})
        if len(out) >= count:
            break
    for o in out:
        o.pop("_t")
    if not _long and out and cfg.get("parts_enabled", True):
        # одна длинная история на стрим может пойти двумя частями — если она не слабее коротких роликов из того же места
        for big in find(words, chat_score, sounds, cfg, 3, duration, lo, hi, clip_points, True, taste, voice):
            same = [o for o in out if o["start"] < big["end"] + 8 and o["end"] > big["start"] - 8]
            if big["parts"].get("рассказ", 0) >= 1.3 and "развязка" in big["parts"] and big["score"] >= max([o["score"] for o in same] or [out[len(out) // 3]["score"]]) * .97:
                out = [o for o in out if o not in same] + [big]
                break
    return out


def own_pick(pool, count, variety="some", taste=None):
    """Из найденных моментов (по убыванию оценки) выбирает count роликов. Самые сильные берём всегда, а разными у разных людей
    бывают только остальные — и только из тех, что почти не слабее. Слабые не берём совсем: пусть роликов будет меньше."""
    pool = sorted(pool, key=lambda o: -o["score"])
    if not pool:
        return []
    top = float(np.mean([o["score"] for o in pool[:3]]))
    good = [o for k, o in enumerate(pool) if k < max(3, count // 2) or o["score"] >= max(top * .62, 4.0)]
    if taste is None or variety == "off" or len(good) <= count:
        return good[:count]
    keep, spare, gap = (.6, 1.35, .8) if variety == "some" else (.4, 1.7, 1.3)  # сколько лучших неприкосновенны, насколько глубоко ищем замену
    n = max(1, math.ceil(count * keep))
    last = good[count - 1]["score"]
    rest = [o for k, o in enumerate(good) if k >= n and k < math.ceil(count * spare) and o["score"] >= last - gap]
    mid = lambda o: min(len(taste) - 1, int((o["start"] + o["end"]) / 2))  # noqa: E731
    rest.sort(key=lambda o: -(.5 * o["score"] + 2.0 * taste[mid(o)]))
    return good[:n] + rest[:count - n]


# вопрос из чата, который стример читает вслух: с него начинается другая тема
_ASKED = re.compile(r"^\W*(?:а |ну )?(?:ты |тебе |тебя |у тебя|где |какой |какая |какое |какие |сколько |почему ты|зачем ты|когда ты|будешь|знаешь|видел[аи]?|играл[аи]?|смотрел[аи]?|можешь|расскажи)", re.I)
_FILL = re.compile(r"^\W*(?:ну|так|вот|а|и|короче|типа|бля|блять|блядь|ладно|окей|ага|угу|да|нет|э+|м+|щас|сейчас|подожди\w*|секунд\w*|давай\w*|слушай\w*)(?:\W+(?:ну|так|вот|а|и|короче|типа|бля|блять|блядь|да|нет|э+|м+))*\W*$", re.I)


def edges(words, s, e, cfg, laugh=None, mine=None):
    """Точные начало и конец. Отрезаем только пустое: раскачку, «спасибо за подписку», вопрос из чата, с которого пошла другая тема.
    Добавляем то, без чего непонятно: вопрос перед ответом, ответ после вопроса, недосказанную фразу, смех.
    laugh — смех по секундам, mine — голос стримера по секундам (по времени стрима). Возвращает (начало, конец фразы)."""
    ph = [p for p in phrases(sorted((w for w in words if s - 9 <= w["start"] <= e + 10), key=lambda w: w["start"])) if p["end"] > s - 8 and p["start"] < e + 8]
    mn, mx = float(cfg["min_clip_seconds"]), max(float(cfg["max_clip_seconds"]), e - s)
    if len(ph) < 3:
        return s, e
    i = i0 = min(range(len(ph)), key=lambda k: abs(ph[k]["start"] - s))
    # последняя фраза, которая в ролик уже вошла (хотя бы наполовину): дальше может идти только пауза
    j = max((k for k in range(len(ph)) if (ph[k]["start"] + ph[k]["end"]) / 2 < e - .05), default=0)
    if j <= i + 1:
        return s, e
    at = lambda arr, a, b: float(arr[max(0, int(a)):max(int(a) + 1, int(b))].max()) if arr is not None and 0 <= int(a) < len(arr) else 0.0  # noqa: E731
    many = Counter(w for p in ph[i:j + 1] for w in set(p["stems"]))
    size = lambda: ph[j]["end"] - ph[i]["start"]  # noqa: E731
    pause = lambda k: ph[k + 1]["start"] - ph[k]["end"] if k + 1 < len(ph) else 9  # noqa: E731
    theme = lambda p: sum(many[w] > 1 for w in set(p["stems"]))  # фраза про то же, что и остальной ролик  # noqa: E731
    live = lambda p: bool(p["heat"] or p["excl"] or _TURN.search(p["text"]) or at(laugh, p["start"], p["end"] + 1.5) > .45)  # noqa: E731
    fill = lambda p: bool(_FILL.match(p["text"]))  # noqa: E731
    asked = lambda p: bool(_ASKED.match(p["text"]) and p["ask"] and p["n"] >= 3 and not p["me"])  # noqa: E731
    empty = lambda p: fill(p) or (bool(p["dull"]) or not theme(p) and p["n"] < 7) and not live(p)  # noqa: E731

    # начало: пока первые фразы пустые — убираем (но не больше 10 секунд и не ответ на вопрос)
    while i < j - 1 and ph[i + 1]["start"] - s < 10 and size() - (ph[i + 1]["start"] - ph[i]["start"]) >= mn and empty(ph[i]) \
            and not (ph[i]["ask"] and pause(i) < 2) and not ph[i + 1]["bad"]:
        i += 1
    # ответ без вопроса или рассказ с середины фразы: берём фразу перед ним
    if i == i0:
        for _ in range(2):
            if not i:
                break
            q = ph[i - 1]
            need = q["ask"] and q["text"].rstrip().endswith("?") and q["n"] >= 3 or ph[i]["bad"] and theme(q)
            if not need or pause(i - 1) > 1.8 or s - q["start"] > 6 or ph[j]["end"] - q["start"] > mx or q["dull"]:
                break
            i -= 1
    # конец: хвост про другое или пустой — убираем целиком; вопрос из чата в последней трети начинает новую тему
    third = ph[i]["start"] + size() * .6
    k = next((k for k in range(i + 2, j + 1) if ph[k]["start"] > third and (asked(ph[k]) or ph[k]["dull"]) and not theme(ph[k])
              and not any(theme(q) or live(q) for q in ph[k:j + 1])), None)
    if k and ph[k - 1]["end"] - ph[i]["start"] >= mn:
        j = k - 1
    while j > i + 2 and ph[j - 1]["end"] - ph[i]["start"] >= mn and e - ph[j - 1]["end"] < 12 \
            and (empty(ph[j]) or asked(ph[j]) and pause(j) < 2 and not theme(ph[j])):
        j -= 1
    # не договорил, вопрос без ответа, дальше смеются — добираем
    for _ in range(2):
        if j + 1 >= len(ph):
            break
        q, p = ph[j + 1], ph[j]
        open_end = not re.search(r"[.!?…]\W*$", p["text"]) and pause(j) < .7
        answer = p["text"].rstrip().endswith("?") and p["n"] >= 3 and pause(j) < 2 and not q["dull"]
        joke = live(q) and theme(q) and pause(j) < 1.2 and at(laugh, q["start"], q["end"] + 2) > .5
        if not (open_end or answer or joke) or q["end"] - e > 6 or q["end"] - ph[i]["start"] > mx:
            break
        j += 1
    return ph[i]["start"], ph[j]["end"]
