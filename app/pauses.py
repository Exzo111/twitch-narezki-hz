"""Поиск лишних пауз (джамп-каты): никто не говорит И тихо. Смех, крики, звуки событий паузой не считаются."""
import subprocess

import numpy as np

from util import NO_WINDOW, ffmpeg_bin

SR = 8000
HOP = 0.05  # шаг анализа громкости, сек


def _loudness(src):
    raw = subprocess.run([ffmpeg_bin(), "-v", "error", "-i", src, "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
                         stdout=subprocess.PIPE, creationflags=NO_WINDOW, timeout=300).stdout
    a = np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0
    n = int(len(a) / (SR * HOP))
    if n == 0:
        return np.zeros(0)
    a = a[: int(n * SR * HOP)].reshape(n, -1)
    return 20 * np.log10(np.sqrt((a ** 2).mean(axis=1)) + 1e-6)


def find_cuts(src, source_offset, words, start, end, max_pause=0.5, keep=0.2):
    """Возвращает вырезы [[a, b], ...] во времени стрима для отрезка [start, end]."""
    db = _loudness(src)
    if not len(db):
        return []
    n = len(db)
    t0, t1 = start - source_offset, end - source_offset
    active = np.zeros(n, bool)
    # речь по словам (с небольшим запасом)
    for w in words or []:
        a = int(max(0, (w["start"] - source_offset - 0.12) / HOP))
        b = int(min(n, (w["end"] - source_offset + 0.15) / HOP + 1))
        active[a:b] = True
    # громкие звуки без слов: смех, крики, удары — тоже «событие», не пауза
    seg = db[max(0, int(t0 / HOP)): min(n, int(t1 / HOP) + 1)]
    if len(seg):
        floor = np.percentile(seg, 20)
        speech_level = np.percentile(seg, 80)
        thr = max(floor + 10, speech_level - 14)
        active |= db > thr
    # сглаживаем: вспышки короче 0.1 сек не считаем
    k = 3
    act = np.convolve(active.astype(float), np.ones(k) / k, mode="same") > 0.34

    cuts = []
    i = max(0, int(t0 / HOP))
    last = min(n, int(t1 / HOP))
    while i < last:
        if not act[i]:
            j = i
            while j < last and not act[j]:
                j += 1
            gap = (j - i) * HOP
            # паузы в самом начале и в самом конце ролика не трогаем — их обрезают границы
            if gap > max_pause and i > int(t0 / HOP) + 1 and j < last - 1:
                a = i * HOP + keep / 2
                b = j * HOP - keep / 2
                if b - a >= 0.15:
                    cuts.append([round(a + source_offset, 2), round(b + source_offset, 2)])
            i = j
        else:
            i += 1
    return cuts
