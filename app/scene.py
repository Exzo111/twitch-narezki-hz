"""Раскладка кадра: обычный стрим (лицо на весь кадр) или игра/видео с вебкой в углу.

Вебка ищется так: лицо маленькое и всё время на одном месте, а вокруг него — неподвижная прямоугольная рамка.
Линии рамки видны на всех кадрах, хотя картинка внутри и снаружи меняется, поэтому берём перепады яркости,
которые держатся почти всегда. Рамки нет — сами игру не включаем: второй человек в комнате, который спокойно сидит с краю,
ничем не отличается от вебки без фона. Область вокруг лица тогда только подсказка (weak) для «Всегда» и редактора.

Вокруг вебки должно быть видно, что это экран компьютера: там либо что-то происходит (игра, видео), либо картинка стоит
мёртво (открытый сайт) — у живой камеры так не бывает, она всегда немного шумит (_dead).
Где у стримера стоит вебка, запоминаем (CAMS): в следующих роликах то же место узнаётся увереннее.
Стример может переключаться посреди ролика (камера на весь экран ↔ игра с вебкой в углу) — тогда отдаём ещё и spans."""
import os
import subprocess
import threading
import time

import cv2
import numpy as np

import faces
from util import NO_WINDOW, WORK, ffmpeg_bin, probe_duration, probe_size, read_json, write_json

W = 960  # на такой ширине ищем рамку
SHOTS = 24  # сколько кадров смотрим
PEN, EDGE, ASP = .15, .5, .8  # подобрано на живых стримах
VER = 3  # версия поиска: в старых роликах неуверенный ответ проверяем заново
CAMS = os.path.join(WORK, "cams.json")  # ник → [[x, y, w, h в долях кадра, когда видели], …]
_lock = threading.Lock()


def known(nick):
    """Места, где у этого стримера уже находили вебку."""
    try:
        return [c for c in (read_json(CAMS, None) or {}).get(nick or "", []) if len(c) == 5]
    except Exception:
        return []


def _remember(nick, box):
    if not nick:
        return
    try:
        with _lock:
            d = read_json(CAMS, None) or {}
            old = [c for c in d.get(nick, []) if len(c) == 5]
            same = [c for c in old if _iou(c, box) > .85]
            # то же место уже знаем — дату не трогаем, чтобы было видно, когда оно появилось
            d[nick] = [c for c in old if c not in same[:1]][-5:] + [same[0] if same else [*[round(float(v), 4) for v in box], time.time()]]
            write_json(CAMS, d)
    except Exception:
        pass  # это только подсказка


def _iou(a, b):
    w = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    h = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    i = max(0, w) * max(0, h)
    return i / max(a[2] * a[3] + b[2] * b[3] - i, 1e-9)


def _read(path, H, pre, vf, n):
    r = subprocess.run([ffmpeg_bin(), "-v", "error", *pre, "-i", path, "-an", "-vf", f"{vf}scale={W}:{H}:flags=area", "-fps_mode", "passthrough",
                        "-frames:v", str(n), "-f", "rawvideo", "-pix_fmt", "bgr24", "-"], stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
    k = len(r.stdout) // (W * H * 3)
    return np.frombuffer(r.stdout[:k * W * H * 3], np.uint8).reshape(k, H, W, 3)


def _frames(path, n=SHOTS):
    """n кадров, равномерно по видео. Сначала только опорные кадры (в разы быстрее), если их мало — обычным чтением."""
    sw, sh = probe_size(path)
    H = int(round(sh * W / sw / 2)) * 2
    fr = _read(path, H, ["-skip_frame", "nokey"], "", 90)
    if len(fr) < 7:  # опорных кадров мало — перематываем к нужным местам, это в разы быстрее, чем читать всё подряд
        dur = max(1.0, probe_duration(path))
        got = [_read(path, H, ["-ss", f"{dur * (i + .5) / 9:.2f}"], "", 1) for i in range(9)]
        got = [g for g in got if len(g)]
        fr = np.concatenate(got) if got else fr
    return fr[np.unique(np.linspace(0, len(fr) - 1, min(n, len(fr))).astype(int))] if len(fr) else fr


def _faces(fr):
    """Все лица на кадрах: (cx, cy, w, h, номер кадра). Кадр крупнее, чем при слежении: на вебке лицо бывает совсем маленьким."""
    H = fr.shape[1]
    kind, det = faces._detector(W, H)
    out = []
    for i, q in enumerate(fr):
        if kind == "yunet":
            det.setScoreThreshold(.5)
            r = det.detect(q)[1]
            out += [(f[0] + f[2] / 2, f[1] + f[3] / 2, f[2], f[3], i) for f in (r if r is not None else [])]
        elif kind == "haar":
            out += [(x + w / 2, y + h / 2, w, h, i) for x, y, w, h in det.detectMultiScale(cv2.cvtColor(q, cv2.COLOR_BGR2GRAY), 1.1, 6, minSize=(24, 24))]
    return np.array(out, float).reshape(-1, 5)


def _still_face(a, n, least=.4):
    """Лицо, которое почти всё время (least — какую часть) стоит на одном месте."""
    best, top = None, 0.0
    for w0 in range(0, len(a), max(1, len(a) // 40)):
        c = a[w0]
        near = a[(np.hypot(a[:, 0] - c[0], a[:, 1] - c[1]) < c[2] * 1.3) & (a[:, 2] > c[2] * .55) & (a[:, 2] < c[2] * 1.8)]
        seen = len(np.unique(near[:, 4])) / n
        if seen > top:
            top, best = seen, near
    if best is None or top < least or len(best) < 2:
        return None
    m = np.median(best, axis=0)
    spread = float(np.hypot(best[:, 0].std(), best[:, 1].std()) / max(m[2], 1))
    return {"cx": m[0], "cy": m[1], "w": m[2], "h": m[3], "seen": top, "spread": spread}


def _edges(fr):
    """Насколько стабильны вертикальные и горизонтальные линии: перепад, который держится почти на всех кадрах."""
    k3 = np.ones((1, 3), np.uint8)  # линия может гулять на пиксель из-за сжатия
    gx, gy = [], []
    for q in fr:
        a = cv2.absdiff(q[:, 2:], q[:, :-2]).max(axis=2)  # центр разницы — пиксель x+1
        b = cv2.absdiff(q[2:], q[:-2]).max(axis=2)
        gx.append(cv2.dilate(np.pad(a, ((0, 0), (1, 0))), k3))
        gy.append(cv2.dilate(np.pad(b, ((1, 0), (0, 0))), k3.T))
    gx, gy = np.stack(gx), np.stack(gy)
    p = 25 if len(fr) >= 6 else 0
    # у границы вебки перепад всё время меняется (снаружи идёт игра), у шкафа или картины на стене — почти постоянный
    y = np.stack([cv2.cvtColor(q, cv2.COLOR_BGR2GRAY) for q in fr]).astype(np.int16)
    live = lambda d: (d.astype(np.float32).std(axis=0) > 7).astype(np.float32)
    lx = np.pad(live(y[:, :, 2:] - y[:, :, :-2]), ((0, 0), (1, 0)))
    ly = np.pad(live(y[:, 2:] - y[:, :-2]), ((1, 0), (0, 0)))
    return np.percentile(gx, p, axis=0), np.percentile(gy, p, axis=0), lx, ly


def _dead(fr):
    """Точки, которые весь ролик стоят мёртво. Так бывает только у картинки с экрана компьютера: камера всегда шумит."""
    return np.stack([cv2.cvtColor(q, cv2.COLOR_BGR2GRAY) for q in fr]).astype(np.float32).std(axis=0) < .3


def _rect(fr, f, hints=()):
    """Рамка вебки вокруг лица f (в координатах маленького кадра): (x0, y0, x1, y1, уверенность, узнали ли место) или None.
    hints — где вебка у этого стримера стояла раньше (в долях кадра)."""
    H = fr.shape[1]
    dead = _dead(fr)
    still = dead.mean() > .25  # на экране открыто что-то неподвижное
    vx, vy, ax, ay = _edges(fr)
    # слабая линия — полбалла, чёткая — балл
    lx = ((vx > 4) * .5 + (vx > 11) * .5) * (.75 + .25 * ax)
    ly = ((vy > 4) * .5 + (vy > 11) * .5) * (.75 + .25 * ay)
    V = np.vstack([np.zeros(W - 1), np.cumsum(lx, axis=0)])  # сколько «линии» от верха до y
    Hh = np.hstack([np.zeros((H - 1, 1)), np.cumsum(ly, axis=1)])
    cx, cy, fw, fh = f["cx"], f["cy"], f["w"], f["h"]
    cov_v = lambda x, a, b: (V[b, x] - V[a, x]) / max(b - a, 1)
    cov_h = lambda y, a, b: (Hh[y, b] - Hh[y, a]) / max(b - a, 1)

    def side(cov, q, a, b, end):
        """Насколько линия похожа на сторону рамки: есть по всей длине и обрывается в углах."""
        c = [a + (b - a) * i // 4 for i in range(5)]
        part = [cov(q, c[i], c[i + 1]) for i in range(4)]
        ext = max(8, (b - a) // 6)
        out = [cov(q, max(0, a - ext - 4), a - 4)] if a > ext + 4 else []
        out += [cov(q, b + 4, b + 4 + ext)] if b + 4 + ext < end else []
        full = .65 * sum(part) / 4 + .35 * min(part)
        return full, (max(out) if out else 0.0)

    def pick(rng, cov, n=30):
        """Самые заметные линии в диапазоне, не ближе 3 px друг к другу."""
        out = []
        for q in sorted(rng, key=lambda t: -cov(t)):
            if cov(q) < .25 or len(out) >= n:
                break
            if all(abs(q - o) > 3 for o in out):
                out.append(q)
        return out
    a, b = int(max(0, cy - fh * .5)), int(min(H, cy + fh * 1.3))
    l, r = int(max(0, cx - fw)), int(min(W, cx + fw))
    lefts = pick(range(int(max(0, cx - fw * 6)), int(max(1, cx - fw * .6))), lambda x: cov_v(x, a, b))
    rights = pick(range(int(min(W - 2, cx + fw * .6)), int(min(W - 1, cx + fw * 6))), lambda x: cov_v(x, a, b))
    tops = pick(range(int(max(0, cy - fh * 3.5)), int(max(1, cy - fh * .5))), lambda y: cov_h(y, l, r))
    bots = pick(range(int(min(H - 2, cy + fh * .7)), int(min(H - 1, cy + fh * 5))), lambda y: cov_h(y, l, r))
    # край кадра тоже может быть границей вебки
    lefts, tops = [-1] + lefts, [-1] + tops
    rights, bots = rights + [W - 1], bots + [H - 1]
    memo = {}

    def v(x, y0, y1):
        if (0, x, y0, y1) not in memo:
            memo[0, x, y0, y1] = None if x < 0 or x >= W - 1 else side(cov_v, x, max(0, y0 + 2), y1 - 1, H - 1)
        return memo[0, x, y0, y1]

    def g(y, x0, x1):
        if (1, y, x0, x1) not in memo:
            memo[1, y, x0, x1] = None if y < 0 or y >= H - 1 else side(cov_h, y, max(0, x0 + 2), x1 - 1, W - 1)
        return memo[1, y, x0, x1]

    def noisy(x0, y0, x1, y1):
        """Экран неподвижен, а сразу за линией — живая камера: значит, это линия внутри вебки (шкаф, картина), а не её край."""
        if not still:
            return 0.0
        a, b, c, d = max(0, x0 + 3), max(1, x1 - 3), max(0, y0 + 3), max(1, y1 - 3)
        out = [dead[c:d, max(0, x0 - 12):x0 - 2]] if x0 > 14 else []
        out += [dead[c:d, x1 + 4:x1 + 14]] if x1 < W - 16 else []
        out += [dead[max(0, y0 - 12):y0 - 2, a:b]] if y0 > 14 else []
        out += [dead[y1 + 4:y1 + 14, a:b]] if y1 < H - 16 else []
        return sum(1 - float(o.mean()) for o in out if o.size) * .3

    def score(x0, y0, x1, y1):
        real = [q for q in (v(x0, y0, y1), v(x1, y0, y1), g(y0, x0, x1), g(y1, x0, x1)) if q is not None]
        if len(real) < 2 or min(q[0] for q in real) < .3:
            return None
        w, h = x1 - x0, y1 - y0
        asp = min(abs(w / h - 16 / 9), abs(w / h - 4 / 3), abs(w / h - 1), .3)
        return (sum(q[0] - PEN * q[1] for q in real) + EDGE * (4 - len(real))) / 4 - ASP * asp  # край кадра — ни за, ни против
    # сначала знакомое место: лицо внутри и рамка там же — искать дальше незачем
    top = None
    for hx, hy, hw, hh, *_ in hints:
        hx0, hy0, hx1, hy1 = hx * W, hy * H, (hx + hw) * W, (hy + hh) * H
        if not (hx0 < cx < hx1 and hy0 < cy < hy1) or fw * 1.6 > hx1 - hx0:
            continue
        near = lambda q, end: [-1] if q < 3 else [end - 1] if q > end - 3 else range(int(round(q)) - 3, int(round(q)) + 3)
        for x0 in near(hx0, W):
            for x1 in near(hx1, W):
                for y0 in near(hy0, H):
                    for y1 in near(hy1, H):
                        s = score(x0, y0, x1, y1)
                        if s is not None and s >= .5 and (top is None or s > top[4]):
                            top = (x0 + 1, y0 + 1, x1 + (x1 >= W - 1), y1 + (y1 >= H - 1), s, True)
    if top:
        return top
    best = None
    for y0 in tops:
        for y1 in bots:
            h = y1 - y0
            if not fh * 1.4 < h < H * .8:
                continue
            good = lambda q: q is None or q[0] >= .3
            ls = [x for x in lefts if good(v(x, y0, y1))]
            rs = [x for x in rights if good(v(x, y0, y1))]
            for x0 in ls:
                for x1 in rs:
                    w = x1 - x0
                    if not fw * 1.6 < w < W * .62 or not .6 < w / h < 2.4:
                        continue
                    s = score(x0, y0, x1, y1)
                    if s is None:
                        continue
                    rank = s - noisy(x0, y0, x1, y1)
                    if best is None or rank > best[0]:
                        best = (rank, (x0 + 1, y0 + 1, x1 + (x1 >= W - 1), y1 + (y1 >= H - 1), s, False))
    return best and best[1]


def _screen(fr, cam):
    """Главный экран: область, где картинка меняется (без неподвижного оформления стрима). (x0, y0, x1, y1)"""
    H = fr.shape[1]
    small = np.stack([cv2.resize(cv2.cvtColor(q, cv2.COLOR_BGR2GRAY), (W // 8, H // 8), interpolation=cv2.INTER_AREA) for q in fr])
    act = small.astype(np.float32).std(axis=0) > 5
    x0, y0, x1, y1 = [int(v / 8) for v in cam]
    act[max(0, y0 - 1):y1 + 1, max(0, x0 - 1):x1 + 1] = False
    n, lab, st, _ = cv2.connectedComponentsWithStats(cv2.morphologyEx(act.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8)))
    full = (0, 0, W, H)
    if n < 2:
        return full
    i = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
    x, y, w, h = [int(v) * 8 for v in st[i, :4]]
    # оформление вокруг игры бывает редко: сужаем, только если меняющаяся область явно меньше кадра, но всё ещё большая
    if w * h > W * H * .85 or w < W * .45 or h < H * .45:
        return full
    return x, y, min(W, x + w), min(H, y + h)


def _alive(fr, cam):
    """Какая часть экрана вокруг вебки меняется по ходу ролика, 0..1."""
    H = fr.shape[1]
    g = np.stack([cv2.resize(cv2.cvtColor(z, cv2.COLOR_BGR2GRAY), (W // 8, H // 8), interpolation=cv2.INTER_AREA) for z in fr]).astype(np.float32).std(axis=0)
    x0, y0, x1, y1 = [int(v / 8) for v in cam]
    m = np.ones(g.shape, bool)
    m[y0:y1 + 1, x0:x1 + 1] = False
    return float((g[m] > 5).mean()) if m.any() else 0.0


def _desktop(fr, cam):
    """Вокруг вебки — неподвижный экран компьютера (сайт, рабочий стол), а в самой вебке — живая камера."""
    d = _dead(fr)
    x0, y0, x1, y1 = [int(v) for v in cam]
    m = np.ones(d.shape, bool)
    m[y0:y1, x0:x1] = False
    return bool(m.any() and d[m].mean() > .35 and d[y0:y1, x0:x1].mean() < .15)


def _ask_ai(fr, q, cfg):
    """Сами не уверены — спрашиваем нейросеть, если она подключена. Ответу не верим на слово: в рамке должно быть то же неподвижное лицо."""
    import ai
    if q and q["w"] > W * .09:
        return None  # лицо крупное: это сама комната стримера, а не окошко в углу
    if not cfg or not ai.active(cfg) or cfg.get("game_layout") == "off":
        return None
    H = fr.shape[1]
    pics = [cv2.imencode(".jpg", fr[i], [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes() for i in np.unique(np.linspace(0, len(fr) - 1, 3).astype(int))]
    b = ai.find_cam(cfg, pics)
    if not b:
        return None
    x0, y0, x1, y1 = b[0] * W, b[1] * H, b[2] * W, b[3] * H
    if q and not (x0 - q["w"] * .3 < q["cx"] < x1 + q["w"] * .3 and y0 - q["h"] * .3 < q["cy"] < y1 + q["h"] * .3):
        return None
    if not q or min(x0, W - x1) > W * .2 or (x1 - x0) * (y1 - y0) > W * H * .3 or _alive(fr, (x0, y0, x1, y1)) < .15:
        return None
    return x0, y0, x1, y1


def _onscreen(crops, idx):
    """Насколько каждый кадр угла похож на то, что там бывает с вебкой (idx — кадры, где в ней точно есть лицо): -1..1.
    Сравниваем в основном комнату за стримером: сам он двигается, комната — нет."""
    c = crops.astype(np.float32)
    ref = np.median(c[idx], axis=0)
    w = 1 / (c[idx].std(axis=0) + 4) ** 2
    w /= w.sum()
    return _onscreen_ref(c, ref, w), ref, w


CW, CH, SAME = 48, 27, .87  # угол с вебкой в мелком виде; с вебкой сходство от .95, без неё — до .77


def _spans(path, fr, a, cam):
    """Когда вебка в углу есть, а когда её убрали (стример развернул камеру на весь экран): [[начало, конец], …] в секундах файла.
    None — она там весь ролик."""
    x0, y0, x1, y1 = cam
    ins = a[(a[:, 0] > x0) & (a[:, 0] < x1) & (a[:, 1] > y0) & (a[:, 1] < y1) & (a[:, 2] < (x1 - x0) * .5)]
    idx = np.unique(ins[:, 4]).astype(int)
    if len(idx) < 3:
        return None
    small = np.stack([cv2.resize(cv2.cvtColor(q, cv2.COLOR_BGR2GRAY)[int(y0):int(y1), int(x0):int(x1)], (CW, CH), interpolation=cv2.INTER_AREA) for q in fr])
    s, ref, w = _onscreen(small, idx)
    if (s > SAME).all():
        return None
    # вебка то есть, то нет: проходим всё видео (только этот угол), чтобы знать место смены с точностью до кадра
    sw, sh = probe_size(path)
    k = sw / W
    box = [int(round(v * k)) // 2 * 2 for v in (x1 - x0, y1 - y0, x0, y0)]
    r = subprocess.run([ffmpeg_bin(), "-v", "error", "-i", path, "-an", "-vf", f"fps=30,crop={box[0]}:{box[1]}:{box[2]}:{box[3]},scale={CW}:{CH}:flags=area,format=gray",
                        "-f", "rawvideo", "-"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
    n = len(r.stdout) // (CW * CH)
    if n < 30:
        return None
    c = np.frombuffer(r.stdout[:n * CW * CH], np.uint8).reshape(n, CH, CW)
    s = np.concatenate([_onscreen_ref(c[i:i + 2000].astype(np.float32), ref, w) for i in range(0, n, 2000)])
    on = s > SAME
    for need in (9, 20):  # вспышки и помехи короче 0.3–0.7 сек сменой не считаем
        edge = np.flatnonzero(np.diff(on.astype(int))) + 1
        cuts = [0, *edge, n]
        for i, j in zip(cuts, cuts[1:]):
            if j - i < need and i > 0 and j < n:
                on[i:j] = on[i - 1]
    edge = [0, *(np.flatnonzero(np.diff(on.astype(int))) + 1), n]
    out = [[round(float(i) / 30, 3), round(float(j) / 30, 3)] for i, j in zip(edge, edge[1:]) if on[i]]
    if out and out[-1][1] >= n / 30 - .05:
        out[-1][1] = round(n / 30 + 5, 3)
    return None if on.all() else out


def _onscreen_ref(c, ref, w):
    d, t = c - (w * c).sum(axis=(1, 2), keepdims=True), ref - (w * ref).sum()
    return (w * d * t).sum(axis=(1, 2)) / np.sqrt((w * d * d).sum(axis=(1, 2)) * (w * t * t).sum() + 1e-6)


def _sure(fr, q, r):
    """Рамка r вокруг лица q — точно вебка?"""
    x0, y0, x1, y1, sure, seen = r
    if q["w"] > W * .09:
        return False  # на вебке в углу лицо маленькое (на живых стримах до .06)
    # на обычном стриме за рамку иногда сходят мебель, картины и окна, поэтому вебка должна стоять у края
    # (по центру — только с очень чёткой рамкой), а вокруг неё — экран компьютера: живой или совсем неподвижный
    side = min(x0, W - x1) < W * .12
    box = (x0, y0, x1, y1)
    return bool(seen or sure >= (.5 if side else .75) and (_alive(fr, box) >= .28 or _desktop(fr, box)))


def _sometimes(fr, a, hints):
    """Вебка в углу только часть ролика, а в остальное время самое заметное лицо — другое (камера на весь экран, люди в видео).
    Ищем маленькое лицо, которое стоит на одном месте хотя бы на части кадров: (лицо, рамка) или None."""
    small = a[a[:, 2] < W * .09]
    for hx, hy, hw, hh, *_ in hints:  # знакомое место: лицо внутри и рамка там же
        ins = small[(small[:, 0] > hx * W) & (small[:, 0] < (hx + hw) * W) & (small[:, 1] > hy * fr.shape[1]) & (small[:, 1] < (hy + hh) * fr.shape[1])]
        idx = np.unique(ins[:, 4]).astype(int)
        q = _still_face(ins, max(1, len(idx))) if len(idx) >= 3 else None
        r = _rect(fr[idx], q, [(hx, hy, hw, hh)]) if q and q["spread"] < .75 else None
        if r and r[5]:
            return q, r
    left = small
    for _ in range(3):
        q = _still_face(left, len(fr), .28)
        if not q:
            return None
        near = np.hypot(left[:, 0] - q["cx"], left[:, 1] - q["cy"]) < q["w"] * 1.5
        idx = np.unique(left[near][:, 4]).astype(int)
        if len(idx) >= 6 and q["spread"] < .5:
            r = _rect(fr[idx], q)
            if r and r[4] >= .55 and _sure(fr[idx], q, r):
                return q, r
        left = left[~near]
    return None


def find(path, cfg=None):
    """Вебка и главный экран в пикселях исходника: {"cam": [x, y, w, h], "game": [...], "face": [cx, cy, w], "sure": …} или None.
    "weak": True — не уверены (скорее обычный стрим): годится, только если человек сам сказал, что стрим игровой.
    "spans": [[начало, конец], …] — вебка в углу только в это время (секунды файла), в остальное — обычный стрим."""
    fr = _frames(path)
    if len(fr) < 2:
        return None
    H = fr.shape[1]
    k = W / probe_size(path)[0]
    a = _faces(fr)
    nick = (cfg or {}).get("_streamer") or ""
    hints = known(nick)
    q = _still_face(a, len(fr))
    if q and (q["w"] > W * .17 or q["spread"] > .75):
        q = None
    r = _rect(fr, q, hints) if q else None
    good = bool(r and _sure(fr, q, r))
    if not good:
        part = _sometimes(fr, a, hints)
        if part:
            (q, r), good = part, True
    if not q:
        return None
    weak = not good
    if good:
        x0, y0, x1, y1, sure, _ = r
        _remember(nick, (x0 / W, y0 / H, (x1 - x0) / W, (y1 - y0) / H))
    elif r and r[4] >= .5:
        x0, y0, x1, y1, sure, _ = r
    else:
        w = min(q["w"] * 4.2, W * .6)
        h = w / 1.5
        x0, y0 = q["cx"] - w / 2, q["cy"] - h * .45
        x0, y0 = min(max(0, x0), W - w), min(max(0, y0), H - h)
        x1, y1, sure = x0 + w, y0 + h, 0.0
    if weak:
        b = _ask_ai(fr, q, cfg)
        if b:
            (x0, y0, x1, y1), weak, sure = b, False, .5
    spans = None if weak else _spans(path, fr, a, (x0, y0, x1, y1))
    game = _screen(fr if spans is None else _during(fr, path, spans), (x0, y0, x1, y1))
    px = lambda a: [int(round(v / k)) for v in (a[0], a[1], a[2] - a[0], a[3] - a[1])]
    out = {"cam": px((x0, y0, x1, y1)), "game": px(game), "face": [int(round(q[n] / k)) for n in ("cx", "cy", "w")], "sure": round(float(sure), 2), "weak": bool(weak), "ver": VER}
    return out if spans is None else {**out, "spans": spans}


def _during(fr, path, spans):
    """Кадры, где вебка в углу (кадры взяты равномерно по видео)."""
    d = probe_duration(path)
    t = [d * i / max(1, len(fr) - 1) for i in range(len(fr))]
    got = [i for i, v in enumerate(t) if any(x <= v < y for x, y in spans)]
    return fr[got] if len(got) >= 2 else fr
