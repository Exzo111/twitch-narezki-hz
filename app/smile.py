"""Реакция на лице стримера: смеётся, удивился, закрыл лицо руками. Нужна там, где он реагирует молча и по звуку момент не виден.

Смотрим кандидатов в ролики по два кадра в секунду, прямо из записи стрима в невысоком качестве: видео не скачиваем.
Лица ищет YuNet, выражение — модель из OpenCV Zoo (MobileFaceNet, Apache-2.0, app/models/expression.onnx).
"""
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np

import faces
from util import APP_DIR, CANCEL, NO_WINDOW, Cancelled, ffmpeg_bin

NET = os.path.join(APP_DIR, "models", "expression.onnx")
FPS, W, H = 2, 960, 540
_EYES = np.array([[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366], [41.5493, 92.3655], [70.7299, 92.2041]], np.float32)
HAPPY, SURPRISED = 3, 6


def _net():
    import onnxruntime as ort
    so = ort.SessionOptions()
    so.intra_op_num_threads = 1
    so.log_severity_level = 4
    return ort.InferenceSession(NET, so, providers=["CPUExecutionProvider"])


def _frames(src, start, dur):
    """Кадры куска: читаем с сети или с диска прямо в память."""
    net = ["-rw_timeout", "20000000"] if re.match(r"https?://", str(src)) else []
    p = subprocess.Popen([ffmpeg_bin(), "-v", "error", *net, "-ss", f"{max(0, start):.2f}", "-t", f"{dur:.2f}", "-i", src, "-an",
                          "-vf", f"fps={FPS},scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
    try:
        while True:
            if CANCEL.is_set():
                raise Cancelled()
            b = p.stdout.read(W * H * 3)
            if len(b) < W * H * 3:
                return
            yield np.frombuffer(b, np.uint8).reshape(H, W, 3)
    finally:
        p.kill()
        p.stdout.close()
        p.wait()


def watch(src, start, dur, cams=()):
    """По кадрам: (в вебке ли лицо, смех 0..1, удивление 0..1) или None, если лица стримера не видно."""
    net, det = _net(), faces._detector(W, H)
    if det[0] != "yunet":
        return []
    out, last = [], None
    for q in _frames(src, start, dur):
        got = det[1].detect(q)[1]
        best = None
        for f in (got if got is not None else []):
            x, y, w, h = f[:4]
            cx, cy = (x + w / 2) / W, (y + h / 2) / H
            # лицо в знакомом углу с вебкой важнее: на экране в это время могут быть люди из видео
            cam = any(c[0] < cx < c[0] + c[2] and c[1] < cy < c[1] + c[3] and .07 < w / W / c[2] < .5 for c in cams)
            if w < 24 or not cam and w < W * .08:
                continue
            if best is None or (cam, w) > best[:2]:
                best = (cam, w, f)
        if best is None:
            out.append(None)
            continue
        m, _ = cv2.estimateAffinePartial2D(best[2][4:14].reshape(5, 2), _EYES, method=cv2.LMEDS)
        if m is None:
            out.append(None)
            continue
        a = cv2.warpAffine(q, m, (112, 112))
        still = last is not None and float(cv2.absdiff(a, last).mean()) < 1.2  # картинка, а не живой человек
        last = a
        if still:
            out.append(None)
            continue
        x = ((a[:, :, ::-1].astype(np.float32) / 255 - .5) / .5).transpose(2, 0, 1)[None]
        o = net.run(None, {"data": x})[0][0]
        e = np.exp(o - o.max())
        e /= e.sum()
        out.append((best[0], float(e[HAPPY]), float(e[SURPRISED])))
    return out


def score(fr):
    """Насколько сильная реакция, 0..1. Кто улыбается весь ролик, получает меньше: важна перемена."""
    if len(fr) < 6:
        return 0.0
    seen = [f for f in fr if f]
    if len(seen) < len(fr) * .25:
        return 0.0
    if sum(f[0] for f in seen) >= len(fr) * .35:  # вебка в углу: большие лица на экране — чужие
        fr = [f if f and f[0] else None for f in fr]
    h = np.array([f[1] if f else 0.0 for f in fr])
    u = np.array([f[2] if f else 0.0 for f in fr])
    there = np.array([f is not None for f in fr])
    n = max(1, int(there.sum()))
    laugh = float((h > .8).sum()) / FPS
    level = float(np.percentile(h[there], 25)) if n else 0.0
    peak = float(np.convolve(h, np.ones(4) / 4, "valid").max())  # смеётся не меньше двух секунд
    v = .6 * min(1.0, laugh / 7) * (1 - .5 * level) + .3 * max(0.0, peak - level) + .2 * min(1.0, float((u > .6).sum()) / FPS / 2)
    # закрыл лицо или отвернулся: лицо было, пропало на 1–4 секунды и вернулось
    gone = 0
    for i, t in enumerate(there):
        if not t:
            gone += 1
            continue
        if 2 <= gone <= 8 and i - gone >= 4 and there[max(0, i - gone - 4):i - gone].mean() > .7:
            v += .15
        gone = 0
    return float(min(1.0, v))


def rate(src, spans, cams=(), tick=None, workers=3):
    """Реакция для каждого куска [(начало, конец), …]: 0..1 или None, если посмотреть не вышло."""
    done, bad = [0], [0]

    def one(q):
        if bad[0] >= 4 and bad[0] == done[0]:
            return None  # видео не открывается вовсе — не ждём каждый кусок
        try:
            fr = watch(src, q[0], q[1] - q[0] + 2, cams)
            v = score(fr) if fr else None
        except Cancelled:
            raise
        except Exception:
            v = None
        bad[0] += v is None
        done[0] += 1
        if tick:
            tick(done[0] / len(spans))
        return v
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(one, spans))
