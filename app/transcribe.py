"""Расшифровка речи (Whisper) с точным временем каждого слова."""
import re
import wave

import numpy as np

from util import log, setup_cuda_dlls

_MODELS = {}

# качество субтитров: модель, ширина поиска, насколько бережно резать тишину
PRESETS = {
    "fast": {"model": "large-v3-turbo", "beam": 1, "vad": 0.5},
    "good": {"model": "large-v3-turbo", "beam": 5, "vad": 0.35},
    "best": {"model": "large-v3", "beam": 5, "vad": 0.3},
}

# фразы, которые Whisper «придумывает» на тишине и шуме
_HALLUCINATIONS = re.compile(
    r"(субтитр|продолжение следует|редактор субтитров|корректор|dimatorzok|спасибо за просмотр|"
    r"подписывайтесь на канал|ставьте лайк|amara\.org|игорь негода)", re.IGNORECASE)


def _preset(cfg):
    return dict(PRESETS.get(cfg.get("subtitle_quality", "good"), PRESETS["good"]))


def _model(name):
    if name in _MODELS:
        return _MODELS[name]
    setup_cuda_dlls()
    from faster_whisper import WhisperModel
    try:
        m = WhisperModel(name, device="cuda", compute_type="float16")
        log(f"Whisper ({name}) работает на видеокарте")
    except Exception as e:
        log(f"⚠ Whisper не смог запуститься на видеокарте ({str(e)[:200]}). Работаю на процессоре — "
            "субтитры будут делаться в 5–10 раз медленнее. Пришли эту строку Claude.")
        m = WhisperModel(name, device="cpu", compute_type="int8")
    _MODELS.clear()
    _MODELS[name] = m
    return m


def read_wav(wav_path, start, end):
    with wave.open(wav_path, "rb") as w:
        sr = w.getframerate()
        a = max(0, int(start * sr))
        b = min(w.getnframes(), int(end * sr))
        w.setpos(a)
        buf = w.readframes(max(0, b - a))
    return np.frombuffer(buf, dtype=np.int16).astype(np.float32) / 32768.0


def _prompt(cfg):
    words = [w.strip() for w in re.split(r"[,\n]", cfg.get("subtitle_dictionary", "") or "") if w.strip()]
    base = "Стрим на Twitch, стример общается с чатом и прохожими."
    return base + (" " + ", ".join(words[:40]) + "." if words else "")


def _run(m, audio, cfg, p, vad):
    kw = dict(language=cfg.get("language") or None, word_timestamps=True, beam_size=p["beam"],
              condition_on_previous_text=False, initial_prompt=_prompt(cfg))
    if vad:
        kw["vad_filter"] = True
        kw["vad_parameters"] = {"threshold": p["vad"], "min_silence_duration_ms": 700, "speech_pad_ms": 300}
    segments, _ = m.transcribe(audio, **kw)
    out = []
    for seg in segments:
        if _HALLUCINATIONS.search(seg.text or ""):
            continue
        if getattr(seg, "no_speech_prob", 0) > 0.8 and getattr(seg, "avg_logprob", 0) < -1.0:
            continue
        for w in seg.words or []:
            txt = w.word.strip()
            if txt:
                out.append((w.start, w.end, txt))
    return out


def transcribe(wav_path, start, end, cfg):
    """Слова в отрезке [start, end] со временем относительно начала стрима."""
    pad = 1.0  # чуть шире, чтобы не обрезать слова на краях
    a0 = max(0.0, start - pad)
    audio = read_wav(wav_path, a0, end + pad)
    if len(audio) < 16000:
        return []
    p = _preset(cfg)
    m = _model(p["model"])
    try:
        words = _run(m, audio, cfg, p, vad=True)
        # шумный IRL: если слов подозрительно мало — пробуем без фильтра тишины и берём лучший вариант
        if len(words) < (end - start) * 0.6:
            alt = _run(m, audio, cfg, p, vad=False)
            if len(alt) > len(words) * 1.3:
                words = alt
    except Exception as e:
        if any(x in str(e).lower() for x in ("cuda", "cudnn", "cublas")):
            log("Ошибка CUDA, переключаюсь на процессор")
            from faster_whisper import WhisperModel
            m = WhisperModel(p["model"], device="cpu", compute_type="int8")
            _MODELS.clear()
            _MODELS[p["model"]] = m
            words = _run(m, audio, cfg, p, vad=True)
        else:
            raise
    out = []
    for s, e, txt in words:
        s, e = a0 + s, a0 + e
        if start - 0.05 <= s <= end:
            out.append({"start": s, "end": e, "text": txt})
    return out
