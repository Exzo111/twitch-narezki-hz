"""Расшифровка речи (Whisper) с точным временем каждого слова."""
import wave

import numpy as np

from util import log, setup_cuda_dlls

_MODEL = None


def _model(cfg):
    global _MODEL
    if _MODEL is not None:
        return _MODEL
    setup_cuda_dlls()
    from faster_whisper import WhisperModel
    name = cfg.get("whisper_model", "large-v3-turbo")
    try:
        _MODEL = WhisperModel(name, device="cuda", compute_type="float16")
        log(f"Whisper ({name}) работает на видеокарте")
    except Exception as e:
        log(f"⚠ Whisper не смог запуститься на видеокарте ({str(e)[:160]}). Работаю на процессоре — "
            "субтитры будут делаться в 5–10 раз медленнее. Пришли эту строку Claude.")
        _MODEL = WhisperModel(name, device="cpu", compute_type="int8")
    return _MODEL


def read_wav(wav_path, start, end):
    with wave.open(wav_path, "rb") as w:
        sr = w.getframerate()
        a = max(0, int(start * sr))
        b = min(w.getnframes(), int(end * sr))
        w.setpos(a)
        buf = w.readframes(max(0, b - a))
    return np.frombuffer(buf, dtype=np.int16).astype(np.float32) / 32768.0


def transcribe(wav_path, start, end, cfg):
    """Слова в отрезке [start, end] со временем относительно начала стрима."""
    audio = read_wav(wav_path, start, end)
    if len(audio) < 16000:
        return []
    m = _model(cfg)
    try:
        segments, _ = m.transcribe(audio, language=cfg.get("language") or None, word_timestamps=True,
                                   vad_filter=True, beam_size=int(cfg.get("whisper_beam", 2)),
                                   condition_on_previous_text=False)
        segments = list(segments)
    except Exception as e:
        if "cuda" in str(e).lower() or "cudnn" in str(e).lower() or "cublas" in str(e).lower():
            global _MODEL
            log("Ошибка CUDA, переключаюсь на процессор")
            from faster_whisper import WhisperModel
            _MODEL = WhisperModel(cfg.get("whisper_model", "large-v3-turbo"), device="cpu", compute_type="int8")
            segments = list(_MODEL.transcribe(audio, language=cfg.get("language") or None,
                                              word_timestamps=True, vad_filter=True)[0])
        else:
            raise
    words = []
    for seg in segments:
        for w in seg.words or []:
            txt = w.word.strip()
            if txt:
                words.append({"start": start + w.start, "end": start + w.end, "text": txt})
    return words
