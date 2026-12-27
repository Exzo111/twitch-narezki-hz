"""StreamClipper — автонарезка стримов Twitch в вертикальные клипы для TikTok.

Запуск:
  python main.py                      — последний стрим канала из config.json
  python main.py <ссылка или id VOD>  — конкретная запись
  python main.py --local файл.mp4 [--chat chat.json] — уже скачанный стрим
  python main.py --watch              — следить за каналом и резать каждый новый стрим
"""
import argparse
import glob
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import shutil
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import ai
import align
import emotes  # noqa: E402
import moments  # noqa: E402
import swears  # noqa: E402
import pick  # noqa: E402
import render  # noqa: E402
import source as src_mod  # noqa: E402
import speech  # noqa: E402
import story  # noqa: E402
import transcribe  # noqa: E402
from util import CANCEL, OUTPUT, WORK, Cancelled, check_cancel, ensure_dirs, for_streamer, load_config, log, progress, render_parallel, save_config  # noqa: E402

STATE = os.path.join(WORK, "processed.json")
PARALLEL = 3  # сколько роликов монтируется одновременно
PAD = 15  # секунд запаса до и после ролика для редактора
EARLY_PAD = 14  # ещё запас слева у скачанного заранее (см. source.COPY_FROM)
PROJECTS = ".projects"


def next_output_dir(channel):
    """готовые_ролики/<ник>/<номер>: у каждого стримера своя папка, стримы нумеруются 1, 2, 3…"""
    import re
    safe = re.sub(r'[<>:"/\\|?*\s]+', "_", str(channel)).strip("._") or "стримы"
    base = os.path.join(OUTPUT, safe)
    os.makedirs(base, exist_ok=True)
    nums = [int(n) for n in os.listdir(base) if n.isdigit() and os.path.isdir(os.path.join(base, n))]
    d = os.path.join(base, str(max(nums, default=0) + 1))
    os.makedirs(os.path.join(d, PROJECTS), exist_ok=True)
    if os.name == "nt":  # служебную папку прячем
        try:
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(os.path.join(d, PROJECTS), 0x02)
        except Exception:
            pass
    return d


def pick_hook(src, src_start, peak, start, end, length, cuts):
    """Самый громкий кусок рядом с пиком (смех, крик, панчлайн) — им ролик начнётся, как тизером."""
    import numpy as np

    import pauses
    if peak is None or peak - start < 4 or end - start < 10:
        return None
    db = pauses._loudness(src)
    if not len(db):
        return None
    hop = pauses.HOP
    lo, hi = max(start + 2.0, peak - 8), min(end - length, peak + 3)
    best, best_t = -1e9, None
    t = lo
    while t <= hi:
        if not any(a - length < t < b for a, b in cuts):
            a = int((t - src_start) / hop)
            b = int((t + length - src_start) / hop)
            seg = db[a:b]
            if len(seg):
                v = float(np.mean(np.sort(seg)[-max(1, len(seg) // 3):]))
                if v > best:
                    best, best_t = v, t
        t += 0.2
    if best_t is None:
        return None
    return [round(best_t, 2), round(best_t + length, 2)]


def cleanup_projects(cfg):
    """Удаляет исходники для редактора старше N дней (сами ролики остаются)."""
    days = int(cfg.get("project_keep_days", 14))
    if days <= 0:
        return
    limit = time.time() - days * 86400
    for d in glob.glob(os.path.join(glob.escape(OUTPUT), "*", PROJECTS, "*")) + glob.glob(os.path.join(glob.escape(OUTPUT), "*", "*", PROJECTS, "*")):
        if not os.path.isdir(d):
            continue
        try:
            if os.path.getmtime(d) < limit:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


def _mmss(sec):
    sec = int(sec)
    return f"{sec // 60}:{sec % 60:02d}"


def _state():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _mark(key):
    st = _state()
    st[key] = time.strftime("%Y-%m-%d %H:%M")
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)


def _fmt(t):
    t = int(t)
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}"


CURRENT = {"out": None, "work": None}  # что сейчас нарезается — чтобы «Отменить» могла всё убрать


def deep_pick(wav, duration, chat, loud, cfg, count, clip_points, timer, taste=None, video=""):
    """Умный отбор: прослушать весь стрим и выбрать отрезки по речи, смеху и чату. Пусто — не вышло, ищем по чату, как раньше."""
    if not speech.fits(cfg) and not transcribe.can_draft():
        log("Умный отбор для этого языка работает только с видеокартой NVIDIA. Ищу моменты по чату и громкости.")
        return []
    t0 = time.time()
    try:
        log(f"Умный отбор: слушаю весь стрим ({duration / 3600:.1f} ч)…")
        noise = {}
        try:
            import sounds
            noise = sounds.listen(wav, lambda x: progress(0.2 + 0.03 * x, "moments", "Ищу смех и крики"))
        except Cancelled:
            raise
        except Exception as e:
            log(f"Смех и крики не распознал ({str(e)[:100]}) — выбираю по речи и чату")
        words = None

        def heard(x):
            progress(0.23 + 0.22 * x, "moments", f"Слушаю стрим: {round(100 * x)}%")
        if speech.fits(cfg):
            try:
                speech.ensure(lambda x: progress(0.23, "moments", f"Скачиваю модель для умного отбора: {round(100 * x)}%"))
                got = speech.listen(wav, duration, heard)
                words = got and [{"start": a, "end": b, "text": t} for a, b, t in transcribe.glue(got)]
            except Cancelled:
                raise
            except Exception as e:
                log(f"Быстрая расшифровка не сработала ({type(e).__name__}: {str(e)[:150]})")
        if words is None and transcribe.can_draft():  # запасной путь: Whisper на видеокарте
            words = transcribe.draft(wav, duration, cfg, heard)
        timer["прослушивание"] = time.time() - t0
        if not words or len(words) < duration / 60 * 8:
            log("Речи в стриме почти нет — ищу моменты по чату и громкости" if words is not None else "Весь стрим прослушать не получилось — ищу моменты по чату и громкости")
            return []
        mine = None
        try:  # чей голос: если стример смотрит видео, разговоры людей из видео — не его моменты
            import voice
            voice.ensure()
            mine = voice.listen(wav, cfg.get("_streamer") or "", lambda x: progress(0.45 + 0.03 * x, "moments", f"Узнаю голос стримера: {round(100 * x)}%"))
            if mine is None:
                log("Голос стримера пока не узнаю — оцениваю все голоса одинаково")
            else:
                log(f"Сам стример говорит {100 * float((mine == 1).sum()) / max(1, float((mine >= 0).sum())):.0f}% времени, остальное — чужие голоса и звуки")
        except Cancelled:
            raise
        except Exception as e:
            log(f"Голос стримера не распознал ({str(e)[:100]}) — оцениваю все голоса одинаково")
        timer["прослушивание"] = time.time() - t0
        score, _, a, b, _ = moments._reaction(duration, chat, loud, cfg)
        # берём с запасом, а потом оставляем лучших: по лицу стримера и по оценкам, которые ставил человек
        got = story.find(words, score, noise, cfg, min(48, count * 2 + 4), duration, a, b, clip_points, voice=mine)
        look_at_faces(video, got, cfg)
        import liking
        like = liking.model(cfg.get("_streamer") or "")
        if like:
            log("Учитываю твои оценки роликов")
        for g in got:
            g["score"] += liking.bonus(like, g["parts"])
        found = len(got)
        got = story.own_pick(got, count, cfg.get("variety", "some"), taste)
        if len(got) < min(count, found):
            log(f"Хороших моментов нашлось {len(got)}, слабые брать не стал")
        log(f"Прослушал весь стрим за {timer['прослушивание'] / 60:.1f} мин: слов {len(words)}, выбрал моментов {len(got)}")
        lag = float(cfg.get("chat_delay_seconds", 6))
        out = []
        for g in got:
            ws, we = max(0.0, g["start"] - 12), min(duration, g["end"] + 14)
            out.append({"parts": g["parts"], "_laugh": noise.get("laugh"), "_mine": mine, "peak": g["peak"], "score": g["score"], "burst_end": g["end"], "span": (g["start"], g["end"]), "why": g["why"], "win_start": ws,
                        "words": [w for w in words if ws <= w["start"] <= we],
                        "chat": [(t - lag, n, m) for t, n, m in chat if ws <= t - lag <= we]})
        return out
    except Cancelled:
        raise
    except Exception as e:
        log(f"Умный отбор не сработал ({type(e).__name__}: {str(e)[:150]}) — ищу моменты по чату и громкости")
        timer["прослушивание"] = time.time() - t0
        return []


def look_at_faces(video, got, cfg):
    """Добавляет к оценке реакцию на лице стримера (часть «лицо»)."""
    if not video or not got:
        return
    t0 = time.time()
    try:
        import scene
        import smile
        cams = [c[:4] for c in scene.known(cfg.get("_streamer"))]
        res = smile.rate(video, [(g["start"], g["end"]) for g in got], cams,
                         lambda x: progress(0.48 + 0.02 * x, "moments", f"Смотрю на лицо стримера: {round(100 * x)}%"))
        for g, v in zip(got, res):
            if v:
                g["parts"]["лицо"] = 1.8 * v
                g["score"] += 1.8 * v
                g["why"] = ", ".join(sorted((k for k in g["parts"] if g["parts"][k] > 0 and k not in ("речь", "начало", "конец", "длина")), key=lambda k: -g["parts"][k])[:2])
        seen = sum(v is not None for v in res)
        log(f"Посмотрел на лицо стримера в {seen} моментах за {time.time() - t0:.0f} сек" if seen else "Посмотреть на лицо стримера не получилось — выбираю без этого")
    except Cancelled:
        raise
    except Exception as e:
        log(f"Реакцию по лицу не посмотрел ({str(e)[:100]}) — выбираю без неё")


def process(source, cfg):
    try:
        return _process(source, cfg)
    finally:
        pool = CURRENT.pop("pool", None)
        if pool:  # отмена или ошибка — недокачанное больше не нужно; ждём, чтобы файлы отпустились и папку можно было стереть
            pool.shutdown(wait=True, cancel_futures=True)


def _process(source, cfg):
    who = getattr(source, "channel", None) or cfg.get("_who") or ""
    cfg = for_streamer(cfg, who)
    if CURRENT.get("on_who"):
        CURRENT["on_who"](cfg.get("_streamer") or "")
    if who and ((cfg.get("profiles") or {}).get(cfg.get("_streamer")) or {}).get("own"):
        log(f"Беру настройки раздела «{cfg['_streamer']}»")
    name = source.name()
    work = os.path.join(WORK, name)
    os.makedirs(work, exist_ok=True)
    CURRENT.update(out=None, work=work)

    timer = {}
    t0 = time.time()
    render.cleanup_animations()
    if not render.folder_backgrounds(cfg.get("_bg_dir")) and not render.balls_enabled(cfg):
        log("⚠ Фонов нет — снизу будет размытый стример. Добавь видео или отметь шарики на вкладке «Фоны».")

    wav = os.path.join(work, "audio.wav")
    if hasattr(source, "freshen"):
        source.freshen(wav, os.path.join(work, "chat.json"))
    progress(0.02, "audio", "Скачиваю звук и чат")
    chat_box = {}

    def get_chat():
        try:
            chat_box["chat"] = source.get_chat(os.path.join(work, "chat.json"))
            cj = getattr(source, "chat_path", None) or os.path.join(work, "chat.json")
            chat_box["emotes"] = emotes.extract(cj, os.path.join(work, "emotes"))
        except Cancelled:
            chat_box["chat"] = []
        except Exception as e:
            log(f"Чат не скачался: {e}")
            chat_box["chat"] = []
    chat_thread = threading.Thread(target=get_chat, daemon=True)
    chat_thread.start()  # чат качается одновременно со звуком
    source.get_audio(wav)
    timer["звук"] = time.time() - t0
    check_cancel()
    progress(0.15, "chat", "Дожидаюсь чат")
    while chat_thread.is_alive():
        chat_thread.join(0.5)
        check_cancel()
    chat = chat_box.get("chat", [])
    emote_map = chat_box.get("emotes") or {}
    timer["чат"] = time.time() - t0 - timer["звук"]
    check_cancel()

    t1 = time.time()
    progress(0.2, "moments", "Ищу яркие моменты")
    log("Анализирую громкость…")
    loud = moments.loudness_per_second(wav)
    duration = source.duration or len(loud)
    want = int(cfg["clips_per_stream"])
    n_cand = max(want + 4, min(want * 2 + 2, 32)) if ai.active(cfg) else want + max(3, want // 4)  # больше 32 — запрос к нейросети слишком длинный
    clip_points = []
    if getattr(source, "vod_id", None):
        import twitch_api
        clip_points = twitch_api.vod_clips(cfg, getattr(source, "channel", None) or cfg["channel"], source.vod_id, getattr(source, "vod_start", None),
                                           duration)
    # подсказки Whisper: название стрима и частые слова чата рядом с моментом (ники, сленг)
    tcfg = dict(cfg, _stream_title=getattr(source, "title", "") or "")
    if not cfg.get("pick_seed") and cfg.get("variety", "some") != "off":
        cfg["pick_seed"] = os.urandom(8).hex()
        save_config({"pick_seed": cfg["pick_seed"]})
    taste = moments.taste(cfg, getattr(source, "vod_id", None) or os.path.basename(str(getattr(source, "video_path", ""))), duration)
    found = deep_pick(wav, duration, chat, loud, tcfg, max(n_cand, want) if ai.active(cfg) else want, clip_points, timer, taste, getattr(source, "look_url", "")) if cfg.get("deep_pick", True) else []
    deep = bool(found)
    if not deep:
        found = moments.find_moments(duration, chat, loud, cfg, n_cand, clip_points, taste)
    if not found:
        log("Не нашёл ни одного яркого момента. Стрим слишком короткий или тихий?")
        return None
    timer["поиск моментов"] = time.time() - t1 - timer.get("прослушивание", 0)
    if len(found) > want and not deep:
        log(f"Нашёл {len(found)} кандидатов — проверю все и оставлю {want} лучших "
            "(запас нужен: часть моментов отсеивается после расшифровки)")

    t1 = time.time()
    pre = pick.PRE_STORY if cfg.get("parts_enabled", True) else pick.PRE
    wins = [(max(0.0, m["peak"] - pre), min(duration, m["peak"] + pick.POST)) for m in found]
    if deep:  # текст уже есть; чистовая расшифровка — только для выбранных роликов, ниже
        wins = []
    # близкие моменты перекрываются — расшифровываем общий кусок один раз, а не дважды
    spans = []
    for a0, b0 in sorted(wins):
        if spans and a0 <= spans[-1][1] + 2:
            spans[-1][1] = max(spans[-1][1], b0)
        else:
            spans.append([a0, b0])
    if len(spans) < len(wins):
        log(f"Моменты частично совпадают — расшифрую {len(spans)} кусков вместо {len(wins)}")
    covered, all_words = [], []
    # пока идут субтитры, видео для готовых моментов уже качается — монтаж потом не ждёт сеть
    early = {}
    pool = CURRENT["pool"] = ThreadPoolExecutor(max_workers=2)

    def fetch_early(m, ws, we):
        """Границы момента известны сразу после его расшифровки — качаем кусок с запасом."""
        try:
            words = [w for w in all_words if ws <= w["start"] <= we]
            bs = [pick.auto_bounds(m["peak"], words, cfg, m.get("burst_end"), allow_story=x) for x in (True, False)]
            a, b = max(0.0, min(q[0] for q in bs) - PAD - EARLY_PAD), min(duration, max(q[1] for q in bs) + PAD + 1)
            if pick.talk_factor(words, *bs[1], duration) < .2:
                return  # приветствие или прощание — в ролики не пойдёт
            if (a, b) in early:
                return  # у соседних моментов границы совпали — этот кусок уже качается
            path = os.path.join(work, f"early_{len(early)}.mp4")
            early[(a, b)] = (path, pool.submit(source.cut, a, b - a, path))
        except Exception as e:
            log(f"Видео заранее не скачать ({str(e)[:80]}) — скачаю при монтаже")
    for i, (a0, b0) in enumerate(spans, 1):
        check_cancel()
        progress(0.25 + 0.3 * (i - 1) / len(spans), "transcribe", f"Делаю субтитры: кусок {i} из {len(spans)}")
        log(f"Расшифровываю кусок {i}/{len(spans)} ({_fmt(a0)}–{_fmt(b0)})…")
        hints = transcribe.chat_hints(chat, a0 - 20, b0 + 20)
        got = transcribe.transcribe(wav, a0, b0, dict(tcfg, _hints=hints))
        log(f"   слов: {len(got)} ({len(got) / max(1.0, b0 - a0):.1f} в секунду)")
        all_words += got
        covered.append((a0, b0))
        if not ai.active(cfg):
            for m, (ws, we) in zip(found, wins):
                if a0 <= ws and we <= b0:
                    fetch_early(m, ws, we)
    all_words = transcribe.merge(all_words)
    cands = []
    for m, (ws, we) in zip(found, wins):
        cands.append({**m, "win_start": ws, "words": [w for w in all_words if ws <= w["start"] <= we]})
    if deep:
        cands = found

    chosen = pick.choose(cands, cfg, duration)
    if deep:  # видео качается, пока идёт чистовая расшифровка
        for c in chosen:
            a, b = max(0.0, c["start"] - PAD - EARLY_PAD), min(duration, c["end"] + PAD + 8)
            path = os.path.join(work, f"early_{len(early)}.mp4")
            early[(a, b)] = (path, pool.submit(source.cut, a, b - a, path))
        # соседние ролики делят общий кусок: расшифровываем его один раз, иначе слова двух расшифровок перемешаются
        joint = []
        for c in chosen:
            a0, b0 = max(0.0, c["start"] - PAD - 2), min(duration, c["end"] + PAD + 8)
            if joint and a0 <= joint[-1][1] + 2:
                joint[-1][1] = max(joint[-1][1], b0)
            else:
                joint.append([a0, b0])
        for i, (a0, b0) in enumerate(joint, 1):
            check_cancel()
            progress(0.45 + 0.1 * (i - 1) / len(joint), "transcribe", f"Делаю субтитры: кусок {i} из {len(joint)}")
            log(f"Расшифровываю кусок {i}/{len(joint)} ({_fmt(a0)}–{_fmt(b0)})…")
            all_words += transcribe.transcribe(wav, a0, b0, dict(tcfg, _hints=transcribe.chat_hints(chat, a0 - 20, b0 + 20)))
            covered.append((a0, b0))
        all_words = transcribe.merge(all_words)
        for c in chosen:
            c["words"] = [w for w in all_words if c["start"] - PAD - 2 <= w["start"] <= c["end"] + PAD + 8]
            log(f"Момент {_fmt(c['start'])}–{_fmt(c['end'])}: {c['why'] or 'речь'}")
            c["start"], c["end"] = story.edges(c["words"], c["start"], c["end"], cfg, c.get("_laugh"), c.get("_mine")) if not c.get("long") else (c["start"], c["end"])
            c["start"], c["end"] = pick.snap(c["words"], c["start"], c["end"], cfg)
    timer["субтитры"] = time.time() - t1
    chosen = pick.split_parts(chosen, cfg)
    out_dir = next_output_dir(who or cfg.get("channel") or "стримы")
    CURRENT["out"] = out_dir
    report = [f"Стрим: {getattr(source, 'title', '')}", f"Источник: {getattr(source, 'url', '') or getattr(source, 'video_path', '')}", ""]

    def gaps(a0, b0):
        """Куски [a0, b0], которые ещё не расшифрованы."""
        out, cur = [], a0
        for ca, cb in sorted(covered):
            if cb <= cur or ca >= b0:
                continue
            if ca > cur:
                out.append((cur, ca))
            cur = max(cur, cb)
        if cur < b0:
            out.append((cur, b0))
        return [(x, y) for x, y in out if y - x > 3]

    # слова для всего исходника с запасом (чтобы в редакторе можно было растянуть ролик)
    for c in chosen:
        c["src_start"] = max(0.0, c["start"] - PAD)
        c["src_end"] = min(duration, c["end"] + PAD)
        for x, y in gaps(c["src_start"], c["src_end"]):
            check_cancel()
            all_words += transcribe.transcribe(wav, x, y, dict(tcfg, _hints=transcribe.chat_hints(chat, x - 20, y + 20)))
            covered.append((x, y))
        all_words = transcribe.merge(all_words)
        c["words"] = [{**w, "mute": swears.is_swear(w["text"])} for w in all_words
                      if c["src_start"] <= w["start"] <= c["src_end"]]

    lag = float(cfg.get("chat_delay_seconds", 6))
    chat_lagged = [(t - lag, nick, msg) for t, nick, msg in chat]
    t1 = time.time()
    results = {}
    lock = threading.Lock()
    done = [0]
    transcribe.unload()  # модель Whisper больше не нужна — освобождаем память под монтаж
    PARALLEL = render_parallel()
    progress(0.55, "render", f"Монтирую {len(chosen)} роликов (по {PARALLEL} сразу)")

    def off(a, b, out):
        """Сдвиг видео относительно субтитров в секундах; 0 — всё на месте или не проверить (тишина)."""
        try:
            d = align.shift(out, wav, a, (b - a) / 2)
        except Exception as e:
            log(f"Не проверил, совпадает ли звук с субтитрами ({str(e)[:80]})")
            d = None
        return 0.0 if d is None or abs(d) <= align.OK else d

    def get_piece(a, b, out):
        """Кусок видео точно из того места, по которому сделаны субтитры: сверяем звук и, если не совпал, вырезаем заново."""
        fetch_piece(a, b, out)
        d = off(a, b, out)
        if not d:
            return
        log(f"Видео не из того места, что субтитры ({_fmt(a)}, сдвиг {d:+.1f} сек) — вырезаю заново…")
        source.cut(a, b - a, out)  # сначала то же место напрямую: заранее скачанный файл мог быть не тот
        if not off(a, b, out):
            return
        total = 0.0  # в записи были обрывы: идём по её сегментам и подбираем место по звуку
        for _ in range(4):
            source.cut_safe(max(0.0, a - total), b - a, out)
            d = off(a, b, out)
            if not d:
                return
            if d != d:  # звука куска нет в стриме — сдвигать некуда
                break
            total += d
        if off(a, b, out):
            log("⚠ Субтитры в этом ролике могут не совпадать с видео. Нажми «Сообщить о проблеме».")

    def fetch_piece(a, b, out):
        """Кусок видео: из скачанного заранее, а если его нет — с Twitch."""
        for (x, y), (path, job) in early.items():
            if x <= a and b <= y + .05:
                try:
                    job.result()
                    return src_mod.cut_piece(path, a - x, b - a, out)
                except Cancelled:
                    raise
                except Exception:
                    break
        source.cut(a, b - a, out)

    def make_clip(i, c):
        check_cancel()
        dur = c["end"] - c["start"]
        log(f"Монтирую ролик {i}/{len(chosen)} ({_fmt(c['start'])}, {dur:.0f} сек)…")
        proj_dir = os.path.join(out_dir, PROJECTS, str(i))
        os.makedirs(proj_dir, exist_ok=True)
        get_piece(c["src_start"], c["src_end"], os.path.join(proj_dir, "source.mp4"))
        cuts = []
        if cfg.get("cut_pauses", True):
            try:
                import pauses
                cuts = pauses.find_cuts(os.path.join(proj_dir, "source.mp4"), c["src_start"], c["words"],
                                        c["start"], c["end"], float(cfg.get("max_pause", 0.5)))
                cut_sec = sum(b - a for a, b in cuts)
                if cuts:
                    log(f"Ролик {i}: убрал паузы — {len(cuts)} шт., {cut_sec:.1f} сек")
            except Exception as e:
                log(f"Паузы не обработаны: {e}")
        hook = None
        if False:  # хук убран (3.16)
            try:
                hook = pick_hook(os.path.join(proj_dir, "source.mp4"), c["src_start"], c["peak"], c["start"], c["end"],
                                 float(cfg.get("hook_seconds", 1.6)), cuts)
            except Exception as e:
                log(f"Хук не выбран: {e}")
        clip_chat = [[round(t, 2), nick, msg] for t, nick, msg in chat_lagged
                     if c["src_start"] <= t <= c["src_end"] and len(msg) <= 40 and not msg.startswith("!")
                     and "http" not in msg]
        used = {}
        for nm, pth in emotes.used_in([m for _, _, m in clip_chat], emote_map).items():
            os.makedirs(os.path.join(proj_dir, "emotes"), exist_ok=True)
            rel = os.path.join("emotes", os.path.basename(pth))
            try:
                shutil.copy2(pth, os.path.join(proj_dir, rel))
                used[nm] = rel
            except OSError:
                pass
        proj = {"name": str(i), "stream": name, "emotes": used, "source": "source.mp4", "source_offset": c["src_start"],
                "source_end": c["src_end"], "start": c["start"], "end": c["end"], "cuts": cuts, "words": c["words"],
                "bg": None, "why": c.get("why", ""), "hook": hook, "chat": clip_chat, "part": c.get("part"),
                "peak": c.get("peak"), "streamer": cfg.get("_streamer") or "", "parts": {k: round(float(v), 3) for k, v in (c.get("parts") or {}).items()},
                "cfg": {k: cfg[k] for k in render.MONTAGE if k in cfg}}
        for old in ("faces.json", "scene.json"):  # могли остаться от прошлой попытки с другим куском
            if os.path.exists(os.path.join(proj_dir, old)):
                os.remove(os.path.join(proj_dir, old))
        with open(os.path.join(proj_dir, "project.json"), "w", encoding="utf-8") as f:
            json.dump(proj, f, ensure_ascii=False, indent=1)
        out = os.path.join(out_dir, f"{i}.mp4")
        note = render.render_project(proj_dir, cfg, out)
        text = " ".join(w["text"] for w in c["words"] if c["start"] <= w["start"] <= c["end"])
        lines = [f"{i}.mp4 — {_fmt(c['start'])}–{_fmt(c['end'])} ({dur:.0f} сек), {note}"]
        if c.get("why"):
            lines.append(f"  почему: {c['why']}")
        lines += [f"  текст: {text[:300]}", ""]
        with lock:
            results[i] = (out, lines)
            done[0] += 1
            progress(0.55 + 0.45 * done[0] / len(chosen), "render", f"Готово роликов: {done[0]} из {len(chosen)}")
        progress(0.55 + 0.45 * done[0] / len(chosen), "clip", out)

    failed = []
    with ThreadPoolExecutor(max_workers=PARALLEL) as ex:
        futs = {ex.submit(make_clip, i, c): i for i, c in enumerate(chosen, 1)}
        for f in as_completed(futs):
            try:
                f.result()
            except Cancelled:
                CANCEL.set()
            except Exception as e:
                log(f"Ролик {futs[f]} не получился с первого раза: {str(e)[:300]}")
                failed.append(futs[f])
    # повторяем неудачные по одному (без нагрузки от параллельного монтажа)
    for i in sorted(failed):
        check_cancel()
        try:
            log(f"Пробую ролик {i} ещё раз…")
            make_clip(i, chosen[i - 1])
        except Cancelled:
            raise
        except Exception as e:
            log(f"Ролик {i} не получился: {e}")
    # раскладка у роликов одного стрима должна быть одинаковой: вебку могли найти только в одном из следующих
    for i in sorted(results):
        check_cancel()
        d = os.path.join(out_dir, PROJECTS, str(i))
        try:
            if render.recheck(d, cfg):
                log(f"Ролик {i}: нашёл вебку по соседним роликам — пересобираю")
                render.render_project(d, cfg, results[i][0])
        except Cancelled:
            raise
        except Exception as e:
            log(f"Ролик {i}: раскладка осталась прежней ({str(e)[:200]})")
    pool.shutdown(wait=True, cancel_futures=True)
    check_cancel()
    timer["монтаж"] = time.time() - t1
    made = []
    for i in sorted(results):
        made.append(results[i][0])
        report += results[i][1]
    total = time.time() - t0
    log("⏱ Время: " + ", ".join(f"{k} {_mmss(v)}" for k, v in timer.items()) + f" — всего {_mmss(total)}")
    if made:  # для индикатора скорости в настройках: сколько заняло на этом компьютере и с какими настройками
        try:
            from util import write_json
            write_json(os.path.join(WORK, "speed.json"), {"render": timer["монтаж"], "subs": timer["субтитры"], "clips": len(made), "cands": len(chosen) + 2 if deep else len(found), "deep": round(timer.get("прослушивание", 0)) if deep else 0,
                       "seconds": sum(c["end"] - c["start"] for c in chosen) / len(chosen),
                       "cfg": {k: cfg.get(k) for k in ("smooth", "glow", "clarity", "zoom_moments", "chat_overlay", "subtitle_quality", "cut_pauses")}})
        except Exception:
            pass
    if not made:
        log("Ни один ролик не смонтировался :(")
        return None

    # таймкоды и тексты — в служебную папку, чтобы в папке с роликами были только видео
    with open(os.path.join(out_dir, PROJECTS, "описание.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(report))
    if not cfg.get("keep_temp_files"):
        shutil.rmtree(work, ignore_errors=True)
    log(f"Готово! Роликов: {len(made)}. Папка: {out_dir}")
    progress(1.0, "done", f"Готово: {len(made)} роликов")
    try:
        import notify
        progress(1.0, "done", "Отправляю ролики в Telegram…") if cfg.get("telegram_enabled") else None
        notify.telegram_batch(cfg, made, who=cfg.get("_streamer") or "", title=getattr(source, "title", "") or "", head=True)
    except Exception as e:
        log(f"Telegram: {e}")
    try:
        import notify
        notify.done(cfg, len(made), out_dir)
    except Exception as e:
        log(f"Уведомление: {e}")
    cleanup_projects(cfg)
    if os.name == "nt" and cfg.get("open_folder_when_done", True):
        try:
            os.startfile(OUTPUT)
        except Exception:
            pass
    return out_dir


def run_twitch(url, cfg):
    work = WORK
    s = src_mod.TwitchSource(url, cfg, work)
    s.work = os.path.join(WORK, s.name())
    CURRENT.update(out=None, work=s.work)
    os.makedirs(s.work, exist_ok=True)
    res = process(s, cfg)
    if res:
        _mark(s.vod_id)
    return res


def run_clips(links, cfg):
    """Готовые клипы по ссылкам: из каждого один ролик целиком — без поиска моментов, чата и вырезания пауз."""
    import clips
    who = cfg.get("_who") or ""
    cfg = for_streamer(cfg, who)
    work = os.path.join(WORK, time.strftime("clips_%Y%m%d_%H%M%S"))
    os.makedirs(work, exist_ok=True)
    CURRENT.update(out=None, work=work)
    t0, items, bad, n = time.time(), [], [], len(links)
    render.cleanup_animations()
    try:
        for k, url in enumerate(links, 1):
            check_cancel()
            show = lambda p, k=k: progress(.02 + .28 * (k - 1 + p) / n, "audio", f"Скачиваю клип {k} из {n}")  # noqa: E731
            show(0)
            path = os.path.join(work, f"{k}.mp4")
            try:
                got = clips.fetch(url, path, work, show)
            except (Cancelled, KeyboardInterrupt):
                raise
            except Exception as e:
                check_cancel()
                log(f"⚠ Клип {k} пропускаю ({url}): {str(e)[:600]}")
                bad.append(url)
                continue
            log(f"Клип {k}: «{got['title']}»{' с канала ' + got['channel'] if got['channel'] else ''}, {got['duration']:.0f} сек")
            items.append({**got, "url": url, "path": path})
        if not items:
            log("Ни один клип не скачался.")
            return None
        t1 = time.time()
        for k, c in enumerate(items, 1):
            check_cancel()
            progress(.3 + .25 * (k - 1) / len(items), "transcribe", f"Делаю субтитры: клип {k} из {len(items)}")
            wav = os.path.join(work, f"{k}.wav")
            src_mod.run([src_mod.ffmpeg_bin(), "-y", "-v", "error", "-i", c["path"], "-vn", "-af", "aresample=async=1:first_pts=0", "-ac", "1", "-ar", "16000",
                         "-c:a", "pcm_s16le", "-map_metadata", "-1", "-fflags", "+bitexact", wav])
            got = transcribe.transcribe(wav, 0.0, c["duration"], dict(cfg, _stream_title=c["title"]))
            log(f"   слов: {len(got)}")
            c["words"] = [{**w, "mute": swears.is_swear(w["text"])} for w in transcribe.merge(got)]
        transcribe.unload()
        t2 = time.time()
        out_dir = next_output_dir(who or "клипы")
        CURRENT["out"] = out_dir
        lock, results, total = threading.Lock(), {}, len(items)
        workers = render_parallel()
        progress(.55, "render", f"Монтирую {total} роликов (по {workers} сразу)")

        def make(i, c):
            check_cancel()
            proj_dir = os.path.join(out_dir, PROJECTS, str(i))
            os.makedirs(proj_dir, exist_ok=True)
            shutil.copy2(c["path"], os.path.join(proj_dir, "source.mp4"))
            proj = {"name": str(i), "stream": c["title"], "emotes": {}, "source": "source.mp4", "source_offset": 0.0, "source_end": c["duration"],
                    "start": 0.0, "end": c["duration"], "cuts": [], "words": c["words"], "bg": None, "why": f"клип: {c['title']}", "hook": None,
                    "chat": [], "part": None, "peak": None, "streamer": cfg.get("_streamer") or "", "url": c["url"],
                    "cfg": {k: cfg[k] for k in render.MONTAGE if k in cfg}}
            with open(os.path.join(proj_dir, "project.json"), "w", encoding="utf-8") as f:
                json.dump(proj, f, ensure_ascii=False, indent=1)
            out = os.path.join(out_dir, f"{i}.mp4")
            note = render.render_project(proj_dir, cfg, out)
            with lock:
                results[i] = (out, f"{i}.mp4 — {c['title']} ({c['duration']:.0f} сек), {note}\n  {c['url']}\n")
                frac = .55 + .45 * len(results) / total
                progress(frac, "render", f"Готово роликов: {len(results)} из {total}")
            progress(frac, "clip", out)
        failed = []
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(make, i, c): i for i, c in enumerate(items, 1)}
            for f in as_completed(futs):
                try:
                    f.result()
                except Cancelled:
                    CANCEL.set()
                except Exception as e:
                    log(f"Ролик {futs[f]} не получился с первого раза: {str(e)[:300]}")
                    failed.append(futs[f])
        for i in sorted(failed):  # повторяем по одному
            check_cancel()
            try:
                make(i, items[i - 1])
            except Cancelled:
                raise
            except Exception as e:
                log(f"Ролик {i} не получился: {e}")
        check_cancel()
        if not results:
            log("Ни один ролик не смонтировался :(")
            return None
        made = [results[i][0] for i in sorted(results)]
        with open(os.path.join(out_dir, PROJECTS, "описание.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(results[i][1] for i in sorted(results)))
        log(f"⏱ Время: скачивание {_mmss(t1 - t0)}, субтитры {_mmss(t2 - t1)}, монтаж {_mmss(time.time() - t2)}")
        log(f"Готово! Роликов: {len(made)}. Папка: {out_dir}")
        if bad:
            log(f"⚠ Не получилось скачать: {len(bad)} из {n}. Причины написаны выше.")
        import notify
        try:
            progress(1.0, "done", "Отправляю ролики в Telegram…") if cfg.get("telegram_enabled") else None
            notify.telegram_batch(cfg, made, nums=sorted(results), who=cfg.get("_streamer") or "", title="Готовые клипы Twitch", head=True)
        except Exception as e:
            log(f"Telegram: {e}")
        progress(1.0, "done", f"Готово: {len(made)} из {n}, остальные не скачались" if bad else f"Готово: {len(made)} роликов")
        try:
            notify.done(cfg, len(made), out_dir)
        except Exception as e:
            log(f"Уведомление: {e}")
        cleanup_projects(cfg)
        return out_dir
    finally:
        if not cfg.get("keep_temp_files"):
            shutil.rmtree(work, ignore_errors=True)


def watch(cfg):
    ch = cfg["channel"]
    if not ch:
        log("Сначала впиши ник стримера в программе: раздел «Стримеры».")
        return
    every = max(5, int(cfg.get("watch_interval_minutes", 20)))
    log(f"Слежу за каналом {ch}. Проверка каждые {every} мин. Закрой окно, чтобы остановить.")
    while True:
        try:
            if src_mod.is_live(ch):
                log("Стрим идёт — подожду, пока закончится.")
            else:
                url = src_mod.latest_vod_url(ch)
                vid = src_mod.vod_id_from(url) if url else None
                if vid and vid not in _state():
                    log(f"Новая запись стрима: {url}")
                    run_twitch(url, cfg)
                else:
                    log("Новых стримов нет.")
        except Exception as e:
            log(f"Ошибка: {e}")
        time.sleep(every * 60)


def main():
    ap = argparse.ArgumentParser(description="Автонарезка стримов в TikTok-клипы")
    ap.add_argument("vod", nargs="?", help="ссылка на запись Twitch или её номер")
    ap.add_argument("--local", help="путь к уже скачанному видео стрима")
    ap.add_argument("--chat", help="JSON чата (TwitchDownloader) для --local")
    ap.add_argument("--watch", action="store_true", help="следить за каналом")
    ap.add_argument("--clips", type=int, help="сколько роликов сделать")
    a = ap.parse_args()

    ensure_dirs()
    cfg = load_config()
    if a.clips:
        cfg["clips_per_stream"] = a.clips
    try:
        if a.watch:
            watch(cfg)
        elif a.local:
            work = os.path.join(WORK, "local")
            os.makedirs(work, exist_ok=True)
            s = src_mod.LocalSource(a.local, a.chat, cfg, work)
            s.work = os.path.join(WORK, s.name())
            os.makedirs(s.work, exist_ok=True)
            process(s, cfg)
        else:
            if not a.vod and not cfg.get("channel"):
                log("Сначала впиши ник стримера в программе: раздел «Стримеры».")
                return
            url = a.vod or src_mod.latest_vod_url(cfg["channel"])
            if not url:
                log(f"У канала {cfg['channel']} нет записей стримов (может, они скрыты или удалены).")
                return
            run_twitch(url, cfg)
    except KeyboardInterrupt:
        log("Остановлено.")
    except Exception:
        traceback.print_exc()
        log("Что-то пошло не так. Скопируй текст ошибки выше и пришли его создателю программы.")


if __name__ == "__main__":
    main()
