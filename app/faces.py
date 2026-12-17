"""Лица в кадре: поиск (YuNet), слежение, кто сейчас говорит, и «операторская» траектория кадра.

Как выбирается, кого показывать:
1. Лица ищутся 5 раз в секунду современным детектором YuNet (видит и профиль, и при плохом свете).
2. Одинаковые лица на соседних кадрах склеиваются в «дорожки» — это один человек.
3. Для каждого человека считается, насколько двигаются губы (за вычетом движения всей головы).
4. Пока кто-то говорит (по субтитрам), камера держит того, у кого губы двигаются заметно активнее.
   Переключение — только если второй явно активнее хотя бы 0.6 сек, а текущий план длился ≥ 1.2 сек,
   чтобы кадр не дёргался туда-сюда.
5. Если оба человека помещаются в кадр — показываем обоих, ничего не переключая.
"""
import os
import subprocess

import cv2
import numpy as np

from util import APP_DIR, NO_WINDOW, ffmpeg_bin, log, probe_size

MODEL = os.path.join(APP_DIR, "models", "face_detection_yunet_2023mar.onnx")
FPS = 5.0
STEP = 1.0 / FPS
DET_W = 640


def ascii_path(path):
    """OpenCV на Windows не открывает файлы, если в пути есть русские буквы (например «C:\\твич нарезки»).
    Такие файлы копируем в папку с латинским путём и открываем оттуда."""
    if path.isascii() or not os.path.exists(path):
        return path
    import shutil
    import tempfile
    for base in (tempfile.gettempdir(), os.environ.get("PUBLIC", ""), os.environ.get("ProgramData", ""), "C:\\"):
        if not base or not base.isascii():
            continue
        d = os.path.join(base, "StreamClipper_cv")
        try:
            os.makedirs(d, exist_ok=True)
            dst = os.path.join(d, os.path.basename(path))
            if not os.path.exists(dst) or os.path.getsize(dst) != os.path.getsize(path):
                shutil.copy2(path, dst)
            return dst
        except OSError:
            continue
    return path


_warned = set()


def _detector(w, h):
    if os.path.exists(MODEL) and hasattr(cv2, "FaceDetectorYN"):
        try:
            d = cv2.FaceDetectorYN.create(ascii_path(MODEL), "", (w, h), 0.6, 0.3, 5000)
            return "yunet", d
        except Exception as e:
            if "yunet" not in _warned:
                _warned.add("yunet")
                log(f"YuNet не запустился ({str(e)[:200]}) — использую старый детектор")
    casc = cv2.CascadeClassifier(ascii_path(os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml")))
    if casc.empty():
        if "haar" not in _warned:
            _warned.add("haar")
            log("Детектор лиц не загрузился — кадр будет по центру")
        return "none", None
    return "haar", casc


def _patch(img, x0, y0, x1, y1):
    h, w = img.shape[:2]
    x0, y0 = max(0, int(x0)), max(0, int(y0))
    x1, y1 = min(w, int(x1)), min(h, int(y1))
    if x1 - x0 < 3 or y1 - y0 < 3:
        return None
    return img[y0:y1, x0:x1]


def _motion(cur, prev, box):
    a = _patch(cur, *box)
    b = _patch(prev, *box)
    if a is None or b is None or a.shape != b.shape:
        return 0.0
    return float(np.mean(cv2.absdiff(a, b)))


def scan(path):
    """Проходит по видео и возвращает список кадров: {t, faces:[{cx,cy,w,h,act}]} в пикселях исходника."""
    sw, sh = probe_size(path)
    W = DET_W
    H = int(round(sh * W / sw / 2)) * 2
    k = sw / W
    kind, det = _detector(W, H)
    proc = subprocess.Popen([ffmpeg_bin(), "-v", "error", "-i", path, "-vf", f"fps={FPS},scale={W}:{H}",
                             "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
    size = W * H * 3
    frames = []
    prev_gray = None
    i = 0
    try:
        from util import CANCEL, Cancelled
        while True:
            if CANCEL.is_set():
                proc.kill()
                raise Cancelled()
            buf = proc.stdout.read(size)
            if len(buf) < size:
                break
            img = np.frombuffer(buf, np.uint8).reshape(H, W, 3)
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            faces = []
            if kind == "yunet":
                _, res = det.detect(img)
                rows = res if res is not None else []
                for r in rows:
                    x, y, w, h = r[:4]
                    if w < 18 or h < 18:
                        continue
                    lm = r[4:14].reshape(5, 2)  # глаза, нос, уголки рта
                    mouth_c = (lm[3] + lm[4]) / 2
                    mw = max(np.linalg.norm(lm[4] - lm[3]) * 1.5, w * 0.38)
                    mouth = (mouth_c[0] - mw / 2, mouth_c[1] - mw * 0.30, mouth_c[0] + mw / 2, mouth_c[1] + mw * 0.55)
                    eye_c = (lm[0] + lm[1]) / 2
                    ew = max(np.linalg.norm(lm[1] - lm[0]) * 1.6, w * 0.5)
                    eyes = (eye_c[0] - ew / 2, eye_c[1] - ew * 0.25, eye_c[0] + ew / 2, eye_c[1] + ew * 0.25)
                    faces.append((x, y, w, h, mouth, eyes, float(r[14])))
            elif kind == "haar":
                eq = cv2.equalizeHist(gray)
                for (x, y, w, h) in det.detectMultiScale(eq, 1.15, 5, minSize=(24, 24)):
                    mouth = (x + w * 0.25, y + h * 0.62, x + w * 0.75, y + h * 0.95)
                    eyes = (x + w * 0.15, y + h * 0.22, x + w * 0.85, y + h * 0.45)
                    faces.append((x, y, w, h, mouth, eyes, 0.8))
            out = []
            for (x, y, w, h, mouth, eyes, score) in faces:
                act = 0.0
                if prev_gray is not None:
                    act = max(0.0, _motion(gray, prev_gray, mouth) - 0.8 * _motion(gray, prev_gray, eyes))
                out.append({"cx": round(float((x + w / 2) * k), 1), "cy": round(float((y + h / 2) * k), 1),
                            "w": round(float(w * k), 1), "h": round(float(h * k), 1),
                            "act": round(float(act), 3), "s": round(float(score), 2)})
            frames.append({"t": round(i * STEP, 2), "faces": out})
            prev_gray = gray
            i += 1
    finally:
        proc.stdout.close()
        proc.wait()
    return {"w": sw, "h": sh, "frames": frames, "detector": kind}


def _tracks(frames, sw):
    """Склеивает лица в дорожки (один человек = одна дорожка)."""
    tracks = []  # {id, pts: {frame_idx: face}}
    active = []
    for fi, fr in enumerate(frames):
        used = set()
        for tr in active:
            last_i, last = tr["last"]
            if fi - last_i > int(FPS * 1.5):
                continue
            best, bd = None, 1e9
            for j, f in enumerate(fr["faces"]):
                if j in used:
                    continue
                d = np.hypot(f["cx"] - last["cx"], f["cy"] - last["cy"])
                ratio = f["w"] / max(last["w"], 1)
                if d < max(last["w"], f["w"]) * 0.9 and 0.5 < ratio < 2.0 and d < bd:
                    best, bd = j, d
            if best is not None:
                used.add(best)
                tr["pts"][fi] = fr["faces"][best]
                tr["last"] = (fi, fr["faces"][best])
        for j, f in enumerate(fr["faces"]):
            if j not in used:
                tr = {"id": len(tracks), "pts": {fi: f}, "last": (fi, f)}
                tracks.append(tr)
        active = [t for t in tracks if fi - t["last"][0] <= int(FPS * 1.5)]
    # склеиваем дорожки одного и того же человека, если детектор его ненадолго потерял
    tracks = [t for t in tracks if len(t["pts"]) >= 3]
    tracks.sort(key=lambda t: min(t["pts"]))
    merged = []
    for tr in tracks:
        first_i, last_tr = min(tr["pts"]), max(tr["pts"])
        f0 = tr["pts"][first_i]
        host = None
        for m in merged:
            before = [i for i in m["pts"] if i < first_i]
            overlap = any(first_i <= i <= last_tr for i in m["pts"])
            if not before or overlap:
                continue
            li = max(before)
            l = m["pts"][li]
            if first_i - li <= int(FPS * 4) and \
                    np.hypot(f0["cx"] - l["cx"], f0["cy"] - l["cy"]) < max(l["w"], f0["w"]) * 1.5:
                host = m
                break
        if host is not None:
            host["pts"].update(tr["pts"])
        else:
            merged.append(tr)
    tracks = merged
    # убираем случайные срабатывания и совсем мелкие лица на фоне
    big = max([np.median([p["w"] for p in t["pts"].values()]) for t in tracks] or [1])
    good = [t for t in tracks if len(t["pts"]) >= 4 and np.median([p["w"] for p in t["pts"].values()]) >= big * 0.35]
    return good


def _speech_mask(n, words, t0):
    m = np.zeros(n, bool)
    for w in words or []:
        a = int(max(0, (w["start"] - t0 - 0.15) * FPS))
        b = int(min(n, (w["end"] - t0 + 0.2) * FPS + 1))
        m[a:b] = True
    return m


def camera(scan_data, crop_w, crop_h, words=None, t0=0.0, speed=5, switch=True):
    """speed 1..10: 1 — камера переключается неохотно и плавно, 10 — сразу; switch=False — без переключений."""
    """Ключевые точки кадра (t, left, top) по времени исходника + список моментов переключения."""
    sw, sh = scan_data["w"], scan_data["h"]
    frames = scan_data["frames"]
    n = len(frames)
    center = ((sw - crop_w) / 2, (sh - crop_h) / 2)
    if n == 0:
        return [(0.0, *center)], []
    tracks = _tracks(frames, sw)
    if not tracks:
        return [(0.0, *center)], []

    # позиция и активность губ каждого человека по кадрам (с заполнением коротких пропусков)
    T = len(tracks)
    present = np.zeros((T, n), bool)
    cx = np.full((T, n), np.nan)
    cy = np.full((T, n), np.nan)
    fw = np.full((T, n), np.nan)
    act = np.zeros((T, n))
    for ti, tr in enumerate(tracks):
        for fi, f in tr["pts"].items():
            present[ti, fi] = True
            cx[ti, fi], cy[ti, fi], fw[ti, fi], act[ti, fi] = f["cx"], f["cy"], f["w"], f["act"]
        idx = np.where(present[ti])[0]
        lo, hi = idx.min(), idx.max()
        for arr in (cx, cy, fw):
            arr[ti, lo:hi + 1] = np.interp(np.arange(lo, hi + 1), idx, arr[ti, idx])
        # между обнаружениями считаем человека «в кадре», если пропуск короткий
        gaps = np.diff(idx)
        for a, g in zip(idx[:-1], gaps):
            if g <= int(FPS * 1.2):
                present[ti, a:a + g] = True
    win = int(FPS * 0.8)
    kernel = np.ones(win) / win
    act_s = np.array([np.convolve(a, kernel, mode="same") for a in act])
    # нормируем активность на «обычную» для каждого лица, чтобы крупное лицо не выигрывало всегда
    for ti in range(T):
        p = act_s[ti][present[ti]]
        base = np.median(p) if len(p) else 0
        act_s[ti] = act_s[ti] - 0.5 * base
    speech = _speech_mask(n, words, t0) if words else np.ones(n, bool)
    speed = int(min(10, max(1, speed)))
    confirm = int(FPS * [1.6, 1.3, 1.0, 0.8, 0.6, 0.5, 0.4, 0.3, 0.25, 0.2][speed - 1])  # сколько ждать
    min_shot = int(FPS * [3.0, 2.5, 2.0, 1.6, 1.2, 1.0, 0.8, 0.6, 0.5, 0.4][speed - 1])  # минимум на одном лице
    ratio = [1.7, 1.6, 1.5, 1.4, 1.3, 1.25, 1.2, 1.15, 1.1, 1.05][speed - 1]  # насколько активнее должен быть второй
    follow = [0.12, 0.15, 0.2, 0.27, 0.35, 0.42, 0.5, 0.6, 0.7, 0.8][speed - 1]  # как быстро камера ведёт лицо

    # выбор, кого показывать
    def visible_main(fi):
        cand = [ti for ti in range(T) if present[ti, fi]]
        if not cand:
            return None
        return max(cand, key=lambda ti: (np.nan_to_num(fw[ti, fi]), act_s[ti, fi]))

    # первый план: тот, кто активнее всех говорит в первые 2 секунды (а не просто самое большое лицо)
    first = slice(0, min(n, int(FPS * 2)))
    scores = []
    for ti in range(T):
        pres = present[ti, first]
        if pres.any():
            scores.append((float(np.mean(act_s[ti, first][pres])) + 0.02 * pres.mean(), ti))
    cur = max(scores)[1] if scores else int(np.argmax(present.sum(axis=1)))
    shot_start = 0
    pending, pending_since = None, 0
    who = np.zeros(n, int)
    for fi in range(n):
        if not present[cur, fi]:
            # текущего человека не видно: держим кадр на месте, а переходим к другому, только если
            # он говорит или текущего нет уже долго
            lost_for = 0
            j = fi
            while j >= 0 and not present[cur, j]:
                lost_for += 1
                j -= 1
            cand = [ti for ti in range(T) if present[ti, fi]]
            if cand:
                alt = max(cand, key=lambda ti: act_s[ti, fi])
                talking = speech[fi] and act_s[alt, fi] > 0.6
                if (talking and lost_for >= int(FPS * 1.0)) or lost_for >= int(FPS * 2.5):
                    cur, shot_start, pending = alt, fi, None
        elif speech[fi] and switch:
            others = [ti for ti in range(T) if ti != cur and present[ti, fi]]
            if others:
                best = max(others, key=lambda ti: act_s[ti, fi])
                if act_s[best, fi] > ratio * max(act_s[cur, fi], 0) + 0.5:
                    if pending != best:
                        pending, pending_since = best, fi
                    elif fi - pending_since >= confirm and fi - shot_start >= min_shot:
                        # склейку ставим туда, где второй начал говорить (с поправкой на сглаживание),
                        # а не туда, где мы в этом убедились
                        back = max(shot_start + min_shot, pending_since - int(FPS * 0.4))
                        who[back:fi] = best
                        cur, shot_start, pending = best, back, None
                else:
                    pending = None
        who[fi] = cur

    # куда смотрит камера: на говорящего или на обоих, если влезают
    targets = []
    for fi in range(n):
        c = who[fi]
        x, y = cx[c, fi], cy[c, fi]
        others = [ti for ti in range(T) if ti != c and present[ti, fi] and not np.isnan(cx[ti, fi])]
        if others and not np.isnan(x):
            o = max(others, key=lambda ti: fw[ti, fi])
            span = abs(cx[o, fi] - x) + max(fw[o, fi], fw[c, fi]) * 1.1
            if span < crop_w * 0.92:
                x = (x + cx[o, fi]) / 2
                y = (y + cy[o, fi]) / 2
        targets.append((x, y))
    xs = np.array([t[0] for t in targets], float)
    ys = np.array([t[1] for t in targets], float)
    ok = ~np.isnan(xs)
    if not ok.any():
        return [(0.0, *center)], []
    ts = np.arange(n)
    xs = np.interp(ts, ts[ok], xs[ok])
    ys = np.interp(ts, ts[ok], ys[ok])

    # плавное ведение внутри одного плана, жёсткая склейка при смене человека
    switches = [fi for fi in range(1, n) if who[fi] != who[fi - 1]]
    keys = []
    camx, camy = xs[0], ys[0]
    dz = crop_w * 0.10
    for fi in range(n):
        t = fi * STEP
        if fi in switches:
            left = min(max(camx - crop_w / 2, 0), sw - crop_w)
            top = min(max(camy - crop_h * 0.42, 0), sh - crop_h)
            keys.append((max(0.0, t - 0.01), left, top))
            camx, camy = xs[fi], ys[fi]
        else:
            if abs(xs[fi] - camx) > dz:
                camx += (xs[fi] - camx - np.sign(xs[fi] - camx) * dz) * follow
            camy += (ys[fi] - camy) * follow * 0.6
        left = min(max(camx - crop_w / 2, 0), sw - crop_w)
        top = min(max(camy - crop_h * 0.42, 0), sh - crop_h)
        keys.append((t, left, top))
    # прореживаем: точка раз в 0.6 сек, но склейки сохраняем
    sw_t = {round(fi * STEP, 2) for fi in switches}
    thin = [keys[0]]
    for i, kk in enumerate(keys[1:], 1):
        near_switch = any(abs(kk[0] - s) < 0.02 for s in sw_t) or any(abs(kk[0] + 0.01 - s) < 0.02 for s in sw_t)
        if near_switch or kk[0] - thin[-1][0] >= 0.6 or i == len(keys) - 1:
            thin.append(kk)
    return thin, [round(t0 + s * STEP, 2) for s in switches]
