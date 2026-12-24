"""Смех, крики и музыка в звуке стрима. Маленькая модель CED-tiny (Apache-2.0), работает на процессоре: 2,5 часа — около минуты.

Вход модели — мел-спектрограмма, как в torchaudio (64 полосы, окно 512, шаг 160); считаем её сами, чтобы не тянуть torch.
"""
import os
import wave

import numpy as np

from util import APP_DIR, check_cancel

GROUPS = {"laugh": [16, 17, 18, 19, 20, 21], "scream": [8, 9, 10, 11, 13, 14], "cry": [22], "music": [27, 137]}
WIN, HOP, SR = 3, 1, 16000  # окно 3 секунды, шаг — секунда


def _filters(n=64, nfft=512):
    pts = 700 * (10 ** (np.linspace(0, 2595 * np.log10(1 + SR / 2 / 700), n + 2) / 2595) - 1)
    f, d = np.linspace(0, SR / 2, nfft // 2 + 1), np.diff(pts)
    s = pts[:, None] - f[None]
    return np.maximum(0, np.minimum(-s[:-2] / d[:-1, None], s[2:] / d[1:, None])).astype(np.float32)


_FB = _filters()
_HANN = np.hanning(513)[:-1].astype(np.float32)


def _mel(x):
    x = np.pad(x, 256, mode="reflect")
    fr = np.lib.stride_tricks.sliding_window_view(x, 512)[::160] * _HANN
    p = np.abs(np.fft.rfft(fr)) ** 2
    m = 10 * np.log10(np.maximum(_FB @ p.T.astype(np.float32), 1e-10))
    return np.maximum(m, m.max() - 120).astype(np.float32)


def listen(wav_path, tick=None):
    """{"laugh": [0..1 по секундам], "scream": …, "cry": …, "music": …}"""
    import onnxruntime as ort
    so = ort.SessionOptions()
    so.intra_op_num_threads = max(1, min(6, (os.cpu_count() or 4) // 2))
    so.log_severity_level = 3
    net = ort.InferenceSession(os.path.join(APP_DIR, "sounds.onnx"), so, providers=["CPUExecutionProvider"])
    out = {k: [] for k in GROUPS}
    with wave.open(wav_path, "rb") as w:
        total, pos, step = w.getnframes() // SR, 0, 64
        while pos < total:
            check_cancel()
            a = max(0, pos - 1)
            w.setpos(a * SR)
            x = np.frombuffer(w.readframes((step + WIN) * SR), dtype=np.int16).astype(np.float32) / 32768
            # окно вокруг секунды: по секунде до и после неё
            need = (min(step, total - pos) + WIN - 1) * SR
            x = np.pad(x, (SR if pos == 0 else 0, 0))[:need]
            m = _mel(np.pad(x, (0, max(0, need - len(x)) + 400)))
            k = min(step, total - pos)
            p = net.run(None, {"feats": np.stack([m[:, i * 100: i * 100 + WIN * 100] for i in range(k)])})[0]
            for g, ids in GROUPS.items():
                out[g].append(p[:, ids].max(axis=1))
            pos += k
            if tick:
                tick(pos / total)
    return {k: np.concatenate(v) if v else np.zeros(0) for k, v in out.items()}
