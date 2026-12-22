"""Проверка, что вырезанное видео — из того же места стрима, что и субтитры.

Субтитры делаются по звуку всего стрима (audio.wav), а видео вырезается отдельно. Если место не совпало (дыры во времени
у записи Twitch, сбой загрузки), слова были бы «из другого видео». Поэтому сравниваем сам звук: ищем звук куска в audio.wav."""
import subprocess

import numpy as np

from util import NO_WINDOW, ffmpeg_bin

RATE = 4000
PROBE = 20.0  # сколько секунд звука сравниваем
NEAR = 6.0  # сначала ищем рядом с нужным местом, потом по всему стриму
OK = 0.15  # такой сдвиг не заметен


def _pcm(path, start=None, dur=None):
    cmd = [ffmpeg_bin(), "-v", "error"]
    if start is not None:
        cmd += ["-ss", f"{max(0.0, start):.3f}"]
    if dur is not None:
        cmd += ["-t", f"{dur:.3f}"]
    cmd += ["-i", path, "-vn", "-af", "aresample=async=1:first_pts=0", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"]
    r = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
    return np.frombuffer(r.stdout, np.int16).astype(np.float32) / 32768


def _best(big, probe):
    """Где probe лучше всего ложится в big: (отсчёт, похожесть 0…1)."""
    n = len(probe)
    if len(big) < n:
        return 0, 0.0
    size = 1 << int(np.ceil(np.log2(len(big) + n)))
    corr = np.fft.irfft(np.fft.rfft(big, size) * np.conj(np.fft.rfft(probe, size)), size)[:len(big) - n + 1]
    cs = np.concatenate([[0.0], np.cumsum(big.astype(np.float64) ** 2)])
    norm = np.sqrt(np.maximum(cs[n:] - cs[:-n], 1e-6)) * np.sqrt(float((probe.astype(np.float64) ** 2).sum()) + 1e-9)
    q = corr / norm
    k = int(np.argmax(q))
    return k, float(q[k])


def shift(piece, wav, start, at):
    """На сколько секунд звук куска (в секунде at от его начала) стоит в audio.wav позже, чем должен; None — не понять (тишина), nan — такого звука в стриме нет."""
    p0 = max(0.0, at - PROBE / 2)
    probe = _pcm(piece, p0, PROBE)
    if len(probe) < RATE * 3 or float(np.sqrt((probe ** 2).mean())) < 0.002:
        return None
    w0 = max(0.0, start + p0 - NEAR)
    k, q = _best(_pcm(wav, w0, PROBE + 2 * NEAR), probe)
    if q > 0.6:
        return w0 + k / RATE - (start + p0)
    whole, best = _pcm(wav), (0, 0.0)
    step = RATE * 600
    for i in range(0, len(whole), step):
        k, q = _best(whole[i:i + step + len(probe)], probe)
        if q > best[1]:
            best = (i + k, q)
    return best[0] / RATE - (start + p0) if best[1] > 0.6 else float("nan")
