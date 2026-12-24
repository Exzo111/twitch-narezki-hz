"""Быстрая расшифровка русской речи на обычном процессоре — для умного отбора, где надо прослушать весь стрим.

GigaAM-v3 (MIT, salute-developers/GigaAM) с пунктуацией, в формате ONNX от проекта sherpa-onnx. Работает через onnxruntime,
который и так стоит вместе с faster-whisper. Модель (160 МБ) скачивается один раз в tools/gigaam.
Мел-спектрограмму считаем сами, как в torchaudio (64 полосы, окно 320, шаг 160, без дополнения краёв).
"""
import hashlib
import os
import re
import shutil
import tarfile
import time
import urllib.request
import wave

import numpy as np

from util import ROOT, check_cancel, log

DIR = os.path.join(ROOT, "tools", "gigaam")
NAME = "sherpa-onnx-nemo-ctc-punct-giga-am-v3-russian-2025-12-16"
URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/{NAME}.tar.bz2"
SHA = "20e41e160efa6f2460a7ef6554cdbbb9e8fffb2b92e6bc708e9406bd8b9256ea"
SR, STEP = 16000, 0.04  # одна отметка модели — 40 мс
MAX_MINUTES = 45  # дольше слушать стрим не станем: быстрее найти моменты по чату


def fits(cfg):
    """Модель знает только русский."""
    return (cfg.get("language") or "ru") == "ru"


def ready():
    return all(os.path.exists(os.path.join(DIR, f)) for f in ("model.int8.onnx", "tokens.txt"))


def ensure(tick=None):
    """Скачивает модель, если её ещё нет."""
    if ready():
        return
    os.makedirs(DIR, exist_ok=True)
    log("Скачиваю модель для умного отбора (160 МБ, один раз)…")
    pack = os.path.join(DIR, "model.tar.bz2.part")
    h, got = hashlib.sha256(), 0
    try:
        with urllib.request.urlopen(urllib.request.Request(URL, headers={"User-Agent": "StreamClipper"}), timeout=40) as r, open(pack, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            while True:
                check_cancel()
                b = r.read(1 << 18)
                if not b:
                    break
                f.write(b)
                h.update(b)
                got += len(b)
                if tick and total:
                    tick(got / total)
        if h.hexdigest() != SHA:
            raise RuntimeError("файл модели скачался с ошибкой")
        with tarfile.open(pack, "r:bz2") as t:
            for m in t:
                name = os.path.basename(m.name)
                if m.isfile() and name in ("tokens.txt", "model.int8.onnx"):
                    check_cancel()
                    with t.extractfile(m) as src, open(os.path.join(DIR, name + ".part"), "wb") as dst:
                        shutil.copyfileobj(src, dst, 1 << 20)
        for name in ("tokens.txt", "model.int8.onnx"):
            os.replace(os.path.join(DIR, name + ".part"), os.path.join(DIR, name))
    finally:
        for name in os.listdir(DIR):
            if name.endswith(".part"):
                try:
                    os.remove(os.path.join(DIR, name))
                except OSError:
                    pass


def _filters(n=64, nfft=320):
    pts = 700 * (10 ** (np.linspace(0, 2595 * np.log10(1 + SR / 2 / 700), n + 2) / 2595) - 1)
    f, d = np.linspace(0, SR / 2, nfft // 2 + 1), np.diff(pts)
    s = pts[:, None] - f[None]
    return np.maximum(0, np.minimum(-s[:-2] / d[:-1, None], s[2:] / d[1:, None])).astype(np.float32)


_FB = _filters()
_HANN = np.hanning(321)[:-1].astype(np.float32)


def _mel(x):
    fr = np.lib.stride_tricks.sliding_window_view(x, 320)[::160] * _HANN
    p = np.abs(np.fft.rfft(fr)) ** 2
    return np.log(np.clip(_FB @ p.T.astype(np.float32), 1e-9, 1e9)).astype(np.float32)


def _cut(x):
    """Где разрезать кусок: самое тихое место между 16-й и 24-й секундой, чтобы не разрубить слово."""
    if len(x) <= 24 * SR:
        return len(x)
    z = x[16 * SR: 24 * SR]
    e = (z[: len(z) // 1600 * 1600].reshape(-1, 1600) ** 2).mean(axis=1)
    e = np.convolve(e, np.ones(3) / 3, mode="same")
    return 16 * SR + int(np.argmin(e[1:-1]) + 1) * 1600 + 800


class Model:
    def __init__(self):
        import onnxruntime as ort
        so = ort.SessionOptions()
        # половина потоков — это обычно настоящие ядра; остальное оставляем компьютеру, чтобы он не тормозил
        so.intra_op_num_threads = max(1, min(8, (os.cpu_count() or 4) // 2))
        so.log_severity_level = 3
        self.net = ort.InferenceSession(os.path.join(DIR, "model.int8.onnx"), so, providers=["CPUExecutionProvider"])
        self.tok = {}
        with open(os.path.join(DIR, "tokens.txt"), encoding="utf-8") as f:
            for line in f:
                a = line.split()
                if a:
                    self.tok[int(a[-1])] = a[0] if len(a) > 1 else " "
        self.blank = max(self.tok)

    def words(self, x):
        """[(начало, конец, слово)] в секундах от начала куска."""
        if len(x) < SR // 2 or float(np.abs(x).max()) < .003:
            return []
        m = _mel(x)
        ids = self.net.run(None, {"features": m[None], "feature_lengths": np.array([m.shape[1]], np.int64)})[0][0].argmax(axis=1)
        out, prev = [], -1
        for k, i in enumerate(ids):
            if i != self.blank and i != prev:
                t = self.tok.get(int(i), "")
                if t == "<unk>":
                    t = ""
                if t.startswith("▁") or t == " " or not out:
                    out.append([k * STEP, k * STEP + .08, t.lstrip("▁ ")])
                else:
                    out[-1][2] += t
                    if re.search(r"\w", t):
                        out[-1][1] = k * STEP + .08
            prev = i
        return [(a, min(b, a + .4 + .12 * len(t)), t.strip("«»\"")) for a, b, t in out if t.strip("«»\"")]


def listen(wav_path, duration, tick=None):
    """Весь стрим текстом: [{"start", "end", "text"}]. None — компьютер слишком медленный."""
    m = Model()
    out, t0, warned = [], time.time(), False
    with wave.open(wav_path, "rb") as w:
        total, pos = min(w.getnframes(), int(duration * SR) + SR), 0
        while total - pos > SR // 2:
            check_cancel()
            w.setpos(pos)
            x = np.frombuffer(w.readframes(min(24 * SR + 1, total - pos)), dtype=np.int16).astype(np.float32) / 32768
            n = _cut(x)
            out += [(pos / SR + a, pos / SR + b, t) for a, b, t in m.words(x[:n])]
            pos += n
            spent, done = time.time() - t0, pos / total
            if spent > 25 and not warned:  # прикидываем, сколько займёт весь стрим
                warned = True
                need = spent / done / 60
                if need > MAX_MINUTES:
                    log(f"Процессор слабый: слушать весь стрим пришлось бы {need:.0f} мин")
                    return None
                log(f"Слушаю речь на процессоре, это займёт примерно {max(1, round(need))} мин")
            if tick:
                tick(done)
    return out
