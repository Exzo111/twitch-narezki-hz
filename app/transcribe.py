"""Расшифровка речи (Whisper) с точным временем каждого слова."""
import os
import re
import threading
import time
import wave

import numpy as np

from util import log, setup_cuda_dlls

_MODELS = {}

# качество субтитров: модель, ширина поиска, насколько бережно резать тишину
PRESETS = {
    # int8_float16 на видеокарте — примерно в 1,5 раза быстрее float16, на точности почти не сказывается
    "fast": {"model": "large-v3-turbo", "beam": 1, "vad": 0.5, "gpu": "int8_float16"},
    "good": {"model": "large-v3-turbo", "beam": 5, "vad": 0.35, "gpu": "int8_float16"},
    # максимум: полная модель и обычный (не пакетный) режим — медленнее, но Whisper слышит фразу целиком с контекстом
    "best": {"model": "large-v3", "beam": 5, "vad": 0.3, "gpu": "float16", "sequential": True},
}

# фразы, которые Whisper «придумывает» на тишине и шуме
_HALLUCINATIONS = re.compile(
    r"(субтитр|продолжение следует|редактор субтитров|корректор|dimatorzok|спасибо за просмотр|"
    r"подписывайтесь на канал|ставьте лайк|amara\.org|игорь негода)", re.IGNORECASE)


def _preset(cfg):
    return dict(PRESETS.get(cfg.get("subtitle_quality", "good"), PRESETS["good"]))


def _model(name, gpu_type="float16"):
    if name in _MODELS:
        return _MODELS[name]
    from util import has_nvidia
    from faster_whisper import WhisperModel
    threads = max(1, (os.cpu_count() or 4) - 1)
    if not has_nvidia():
        log(f"Whisper ({name}) работает на процессоре ({threads} потоков): видеокарты NVIDIA нет. "
            "Если субтитры долгие — поставь «Качество распознавания → Быстро».")
        m = WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=threads)
    else:
        setup_cuda_dlls()
        try:
            # старые видеокарты (GTX 10xx и раньше) не умеют float16 — для них int8 / float32, но всё равно на GPU
            m, last = None, None
            for ct in dict.fromkeys([gpu_type, "float16", "int8", "float32"]):
                try:
                    m = WhisperModel(name, device="cuda", compute_type=ct)
                    break
                except ValueError as e:
                    last = e
            if m is None:
                raise last
            log(f"Whisper ({name}) работает на видеокарте ({ct})")
        except Exception as e:
            log(f"⚠ Whisper не смог запуститься на видеокарте ({str(e)[:200]}). Работаю на процессоре — "
                "субтитры будут делаться в 5–10 раз медленнее. Пришли эту строку создателю программы.")
            m = WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=threads)
    _MODELS.clear()
    _MODELS[name] = m
    return m


def unload():
    """Выгружает модель Whisper из памяти (и видеопамяти) — перед монтажом она уже не нужна."""
    _MODELS.clear()
    import gc
    gc.collect()


_CLEAN_AF = "highpass=f=90,lowpass=f=7800,afftdn=nf=-25,dynaudnorm=f=200:g=11:p=0.9:m=8"


def speech_audio(wav_path, start, end):
    """Кусок звука, подготовленный для распознавания: без гула ветра/машин и шипения, тихая речь подтянута.
    Сам audio.wav не трогаем — по его громкости ищутся моменты."""
    try:
        import subprocess
        from util import NO_WINDOW, ffmpeg_bin
        r = subprocess.run([ffmpeg_bin(), "-v", "error", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}",
                            "-i", wav_path, "-af", _CLEAN_AF, "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120,
                           creationflags=NO_WINDOW)
        a = np.frombuffer(r.stdout, np.int16).astype(np.float32) / 32768.0
        if r.returncode == 0 and len(a) > 16000:
            return a
    except Exception:
        pass
    return read_wav(wav_path, start, end)


def read_wav(wav_path, start, end):
    with wave.open(wav_path, "rb") as w:
        sr = w.getframerate()
        a = max(0, int(start * sr))
        b = min(w.getnframes(), int(end * sr))
        w.setpos(a)
        buf = w.readframes(max(0, b - a))
    return np.frombuffer(buf, dtype=np.int16).astype(np.float32) / 32768.0


def _dict_words(cfg):
    return [w.strip() for w in re.split(r"[,\n]", cfg.get("subtitle_dictionary", "") or "") if w.strip()]


def fix_with_dictionary(words, cfg):
    """Если Whisper написал слово почти как в словаре (кавайй → кавай) — ставим написание из словаря."""
    import difflib
    vocab = [w for w in _dict_words(cfg) if " " not in w and len(w) >= 4]
    if not vocab:
        return words
    low = {v.lower(): v for v in vocab}
    out = []
    for s, e, txt in words:
        m = re.match(r"^(\W*)(.*?)(\W*)$", txt)
        pre, core, post = m.groups() if m else ("", txt, "")
        k = core.lower()
        if len(k) >= 4 and k not in low:
            best = difflib.get_close_matches(k, low.keys(), n=1, cutoff=0.8)
            if best:
                core = low[best[0]]
        out.append((s, e, pre + core + post))
    return out


def _prompt(cfg):
    words = _dict_words(cfg)
    base = "Стрим на Twitch, стример общается с чатом и прохожими."
    title = (cfg.get("_stream_title") or "").strip()
    if title:  # название стрима подсказывает тему и имена
        base += " Стрим: " + title[:120] + "."
    return base + (" " + ", ".join(words[:20]) + "." if words else "")


def _hotwords(cfg):
    """Ники и слова из словаря + слова, которые чат часто писал рядом с этим моментом."""
    words = _dict_words(cfg)[:15] + list(cfg.get("_hints") or [])[:10]
    return ", ".join(dict.fromkeys(words)) or None


_COMMON = set("""это что как так вот там тут уже ещё еще было было есть если когда чтобы только очень сейчас просто
давай давайте ладно хорошо может можно нужно надо тоже даже вообще конечно короче типа кстати привет пока всем
спасибо стрим стрима стример чата чатик ахах ахаха хахах ахахах лолол lol kek kekw ору бля блять""".split())


def chat_hints(chat, t0, t1, n=10):
    """Самые частые «необычные» слова чата в окне — подсказка Whisper, как писать имена и сленг этого стрима."""
    from collections import Counter
    cnt, form = Counter(), {}
    for t, nick, msg in chat:
        if t0 <= t <= t1:
            for w in set(re.findall(r"[A-Za-zА-Яа-яЁё][\wЁё-]{3,}", str(msg))):
                lw = w.lower()
                if lw not in _COMMON and not lw.startswith("http"):
                    cnt[lw] += 1
                    form.setdefault(lw, w)
    # только похожее на имена и слова (не смайлики вида catJAM/xdd/KEKW — они Whisper только сбивают)
    def ok(w):
        f = form[w]
        return (re.search(r"[А-Яа-яЁё]", f) is not None) or (f[:1].isupper() and f[1:].islower())
    return [form[w] for w, c in cnt.most_common(n * 3) if c >= 4 and ok(w)][:max(1, n // 2)]


def _batched(m):
    """Пакетный режим: куски по 30 сек расшифровываются на видеокарте одновременно — в 2–4 раза быстрее."""
    b = getattr(m, "_sc_batched", None)
    if b is None:
        from faster_whisper import BatchedInferencePipeline
        b = BatchedInferencePipeline(model=m)
        try:
            m._sc_batched = b
        except Exception:
            pass
    return b


def _run(m, audio, cfg, p, vad, plain=False):
    kw = dict(language=cfg.get("language") or None, word_timestamps=True, beam_size=p["beam"],
              condition_on_previous_text=False, initial_prompt=_prompt(cfg),
              # защита от зацикливания на шуме: меньше повторных попыток, штраф за повторы
              temperature=[0.0, 0.3, 0.6], repetition_penalty=1.05,
              no_repeat_ngram_size=6,
              hotwords=None if plain else _hotwords(cfg))
    if plain:  # запасной проход: без подсказок, обычный (не пакетный) режим с повторными попытками
        kw.update(initial_prompt="Разговор на русском языке.", temperature=[0.0, 0.2, 0.4, 0.6, 0.8])
    vad_p = {"threshold": p["vad"], "min_silence_duration_ms": 700, "speech_pad_ms": 300}
    on_gpu = "cuda" in str(getattr(getattr(m, "model", None), "device", "")).lower()
    segments = None
    if on_gpu and not plain and not p.get("sequential"):
        try:
            bkw = dict(kw, batch_size=12)
            if vad:
                bkw.update(vad_filter=True, vad_parameters=vad_p)
            else:
                dur = len(audio) / 16000
                bkw["clip_timestamps"] = [{"start": a, "end": min(dur, a + 28.0)}
                                          for a in np.arange(0, dur, 28.0) if dur - a > 0.3]
            segments, _ = _batched(m).transcribe(audio, **bkw)
            segments = list(segments)
        except Exception as e:
            msg = str(e).lower()
            if "out of memory" not in msg and any(x in msg for x in ("cudnn", "cublas", "cuda driver")):
                raise
            log(f"Пакетный режим Whisper не сработал ({str(e)[:80]}), работаю обычным")
            segments = None
    if segments is None:
        if vad:
            kw["vad_filter"] = True
            kw["vad_parameters"] = vad_p
        segments, _ = m.transcribe(audio, **kw)
    out, probs = _Words(), []
    for seg in segments:
        if _HALLUCINATIONS.search(seg.text or ""):
            continue
        if getattr(seg, "no_speech_prob", 0) > 0.8 and getattr(seg, "avg_logprob", 0) < -1.0:
            continue
        # выдуманный текст: Whisper сам не уверен или повторяет одно и то же
        if getattr(seg, "avg_logprob", 0) < -1.6 or getattr(seg, "compression_ratio", 0) > 2.8:
            continue
        for w in seg.words or []:
            txt = w.word.strip()
            if txt:
                out.append((w.start, w.end, txt))
                probs.append(float(getattr(w, "probability", 0.5) or 0))
    out.conf = sum(probs) / len(probs) if probs else 0.0
    return out


class _Words(list):
    conf = 0.0


def _run_limited(m, audio, cfg, p, vad, plain=False):
    """Тот же _run, но если Whisper завис на куске (бывает на шуме) — бросаем этот кусок, а не всю нарезку."""
    seconds = len(audio) / 16000
    limit = 45 + (5 if plain else 3) * seconds
    box = {}

    def work():
        try:
            box["words"] = _run(m, audio, cfg, p, vad, plain)
        except BaseException as e:  # noqa
            box["err"] = e

    t = threading.Thread(target=work, daemon=True)
    t.start()
    from util import CANCEL, Cancelled
    t_end = time.time() + limit
    while t.is_alive() and time.time() < t_end:
        t.join(0.5)
        if CANCEL.is_set():
            raise Cancelled()  # Whisper дорешает кусок в фоне, нарезка уже остановлена
    if t.is_alive():
        log(f"⚠ Whisper завис на куске {seconds:.0f} сек — пропускаю его и перезапускаю модель")
        _MODELS.clear()  # следующий кусок пойдёт на свежей модели, зависшая не мешает
        raise TimeoutError("whisper stuck")
    if "err" in box:
        raise box["err"]
    return box["words"]


def glue(words):
    """«какая», «-то» → «какая-то», «25», «%» → «25%»: Whisper отдаёт их отдельными словами, на экране это выглядит как ошибка."""
    out = []
    for s, e, t in words:
        if out and s - out[-1][1] < .4 and (re.match(r"-[^\W\d_]", t) and re.search(r"\w$", out[-1][2]) or t.strip(".,!?") == "%"):
            out[-1] = (out[-1][0], max(e, out[-1][1]), out[-1][2] + t)
        elif t.strip("-–—.,!?… "):
            out.append((s, e, t))
        elif out and t.strip() and not re.search(r"[.!?…,]$", out[-1][2]) and t.strip()[0] in ".,!?…":
            out[-1] = (out[-1][0], out[-1][1], out[-1][2] + t.strip())
    return out


def merge(words):
    """Соседние расшифрованные куски немного перекрываются — слово на стыке не должно повториться."""
    key = lambda w: re.sub(r"\W+", "", w["text"].lower())
    out = []
    for w in sorted(words, key=lambda q: q["start"]):
        if any(key(p) == key(w) and abs(p["start"] - w["start"]) < .25 for p in out[-3:]):
            continue
        out.append(w)
    return out


def can_draft():
    """Слушать весь стрим есть смысл только на видеокарте: на процессоре это часы."""
    from util import has_nvidia
    return bool(has_nvidia())


def draft(wav_path, duration, cfg, tick=None):
    """Черновой текст всего стрима для отбора моментов: быстро, без вторых проходов. None — видеокарта не справилась."""
    p = dict(_preset(cfg), beam=1)
    p.pop("sequential", None)
    out, step, fails, t = [], 300.0, 0, 0.0
    while t < duration - 1:
        b = min(duration, t + step)
        try:
            m = _model(p["model"], p.get("gpu", "float16"))
            if "cuda" not in str(getattr(getattr(m, "model", None), "device", "")).lower():
                return None  # модель не поднялась на видеокарте: на процессоре весь стрим — слишком долго
            a0 = max(0.0, t - 1)
            for s, e, txt in glue(_run_limited(m, speech_audio(wav_path, a0, b + 1), dict(cfg, _hints=None), p, vad=True)):
                if t <= a0 + s < b:
                    out.append({"start": a0 + s, "end": a0 + e, "text": txt})
        except TimeoutError:
            fails += 1
        if fails > 2:
            return None
        t = b
        if tick:
            tick(t / duration)
    return merge(out)


def transcribe(wav_path, start, end, cfg):
    """Слова в отрезке [start, end] со временем относительно начала стрима."""
    pad = 1.0  # чуть шире, чтобы не обрезать слова на краях
    a0 = max(0.0, start - pad)
    audio = speech_audio(wav_path, a0, end + pad)
    if len(audio) < 16000:
        return []
    p = _preset(cfg)
    m = _model(p["model"], p.get("gpu", "float16"))
    try:
        words = _run_limited(m, audio, cfg, p, vad=True)
        # шумный IRL: слов подозрительно мало (обычная речь — 2–3 слова в секунду) — второй проход
        # без фильтра тишины и без подсказок, обычным режимом; берём его, если в нём больше уверенных слов
        if len(words) < (end - start) * 1.2:
            try:
                alt = _run_limited(_model(p["model"], p.get("gpu", "float16")), audio, cfg, p, vad=False, plain=True)
            except TimeoutError:
                alt = []
            score = lambda ws: len(ws) * max(0.0, getattr(ws, "conf", 0) - 0.3)  # noqa: E731
            if getattr(alt, "conf", 0) >= 0.45 and score(alt) > score(words) * 1.15:
                log(f"   второй проход дал больше слов: {len(alt)} вместо {len(words)}")
                words = alt
    except TimeoutError:
        return []
    except Exception as e:
        if any(x in str(e).lower() for x in ("cuda", "cudnn", "cublas")):
            log("Ошибка CUDA, переключаюсь на процессор")
            from faster_whisper import WhisperModel
            m = WhisperModel(p["model"], device="cpu", compute_type="int8", cpu_threads=max(1, (os.cpu_count() or 4) - 1))
            _MODELS.clear()
            _MODELS[p["model"]] = m
            words = _run(m, audio, cfg, p, vad=True)
        else:
            raise
    words = glue(fix_with_dictionary(words, cfg))
    out = []
    for s, e, txt in words:
        s, e = a0 + s, a0 + e
        if start - 0.05 <= s <= end:
            out.append({"start": s, "end": e, "text": txt})
    return out
