"""«Залипательные» анимации для нижней половины ролика. Каждый раз новые (случайные)."""
import colorsys
import math
import subprocess

import cv2
import numpy as np

from util import NO_WINDOW, check_cancel, ffmpeg_bin, video_encoder_args

FPS = 30
SUB = 4  # шагов физики на кадр


def _bgr(h, s=0.85, v=1.0):
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, s, v)
    return (int(b * 255), int(g * 255), int(r * 255))


class _Writer:
    def __init__(self, path, W, H):
        self.p = subprocess.Popen(
            [ffmpeg_bin(), "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}",
             "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
             "-pix_fmt", "yuv420p", path],
            stdin=subprocess.PIPE, creationflags=NO_WINDOW)
        self.n = 0

    def write(self, img):
        if self.n % 30 == 0:
            try:
                check_cancel()
            except Exception:
                self.p.kill()
                raise
        self.n += 1
        self.p.stdin.write(img.tobytes())

    def close(self):
        self.p.stdin.close()
        if self.p.wait() != 0:
            raise RuntimeError("Не удалось записать анимацию")


class _Particles:
    def __init__(self, size=3):
        self.size = size
        self.items = []  # [x, y, vx, vy, life, color]

    def burst(self, pts, color, rng, speed=(120, 420)):
        for x, y, nx, ny in pts:
            sp = rng.uniform(*speed)
            a = rng.uniform(-0.6, 0.6)
            vx = (nx * math.cos(a) - ny * math.sin(a)) * sp
            vy = (nx * math.sin(a) + ny * math.cos(a)) * sp
            self.items.append([x, y, vx, vy, rng.uniform(0.6, 1.2), color])

    def step(self, dt, g):
        for p in self.items:
            p[0] += p[2] * dt
            p[1] += p[3] * dt
            p[3] += g * 0.5 * dt
            p[4] -= dt
        self.items = [p for p in self.items if p[4] > 0]

    def draw(self, img):
        for x, y, _, _, life, col in self.items:
            k = min(1.0, life)
            c = tuple(int(ch * k) for ch in col)
            cv2.circle(img, (int(x), int(y)), max(1, int(self.size * (0.5 + 0.5 * k))), c, -1, cv2.LINE_AA)


def rings(path, dur, W, H, seed):
    """Шарик внутри вращающихся колец с прорезями: попал в прорезь — кольцо разлетается."""
    rng = np.random.default_rng(seed)
    cx, cy = W / 2, H / 2
    maxR = min(W, H) / 2 - 24
    br = 13
    g = 950.0
    bg = np.zeros((H, W, 3), np.uint8)
    bg[:] = (12, 8, 8)

    def new_level():
        nonlocal br
        h0 = rng.random()
        br = 13
        if rng.random() < 0.45:
            br = 8
            # спираль: много тонких колец, прорези сдвинуты лесенкой, всё крутится вместе
            n = int(rng.integers(18, 27))
            minR = 48
            step = (maxR - minR) / (n - 1)
            base, shift = rng.uniform(0, 360), rng.uniform(9, 16) * rng.choice([-1, 1])
            spd = rng.uniform(45, 80) * rng.choice([-1, 1])
            gap = rng.uniform(32, 44)
            col = _bgr(h0, 0.55, 0.95)
            lst = [{"r": minR + k * step, "rot": (base + k * shift) % 360, "spd": spd, "gap": gap, "col": col,
                    "alive": True} for k in range(n)]
            return lst, max(3, int(step * 0.3))
        n = int(rng.integers(8, 17))
        minR = 64
        step = (maxR - minR) / (n - 1)
        mono = rng.random() < 0.4
        lst = []
        for k in range(n):
            lst.append({
                "r": minR + k * step,
                "rot": rng.uniform(0, 360),
                "spd": rng.uniform(35, 75) * (1 if k % 2 == 0 else -1) * (1 if rng.random() < 0.5 else -1),
                "gap": rng.uniform(50, 72),
                "col": _bgr(h0 + (0 if mono else k / n * 0.7), 0.75, 1.0),
                "alive": True,
            })
        return lst, max(3, int(step * 0.32))

    level, thick = new_level()
    pos = np.array([cx + rng.uniform(-10, 10), cy], float)
    vel = np.array([rng.uniform(-300, 300), rng.uniform(-200, 0)], float)
    trail = []
    parts = _Particles()
    ball_h = rng.random()
    w = _Writer(path, W, H)
    dt = 1.0 / (FPS * SUB)
    for _ in range(int(dur * FPS) + 2):
        for _ in range(SUB):
            vel[1] += g * dt
            pos += vel * dt
            for r in level:
                r["rot"] = (r["rot"] + r["spd"] * dt) % 360
            alive = [r for r in level if r["alive"]]
            d = pos - (cx, cy)
            dist = float(np.hypot(*d))
            if alive:
                ring = alive[0]
                inner = ring["r"] - thick / 2
                if dist + br > inner:
                    ang = math.degrees(math.atan2(d[1], d[0])) % 360
                    local = (ang - ring["rot"]) % 360
                    if local < ring["gap"] and dist < ring["r"] + thick:
                        if dist > ring["r"]:
                            ring["alive"] = False
                            pts = []
                            for t in np.linspace(0, 2 * math.pi, 70, endpoint=False):
                                pts.append((cx + ring["r"] * math.cos(t), cy + ring["r"] * math.sin(t),
                                            math.cos(t), math.sin(t)))
                            parts.burst(pts, ring["col"], rng)
                    else:
                        n = d / max(dist, 1e-6)
                        vn = vel @ n
                        if vn > 0:
                            vel -= 2 * vn * n
                            tang = np.array([-n[1], n[0]])
                            vel += tang * rng.uniform(-60, 60)
                            sp = float(np.hypot(*vel))
                            sp2 = min(max(sp, 520), 1050)
                            vel *= sp2 / max(sp, 1e-6)
                        pos = np.array([cx, cy]) + n * (inner - br - 0.5)
            elif dist > maxR + 80:
                level, thick = new_level()
                pos = np.array([cx, cy], float)
                vel = np.array([rng.uniform(-300, 300), -200.0])
                ball_h = rng.random()
            parts.step(dt, g)
        img = bg.copy()
        for r in level:
            if r["alive"]:
                cv2.ellipse(img, (int(cx), int(cy)), (int(r["r"]), int(r["r"])), 0,
                            r["rot"] + r["gap"], r["rot"] + 360, r["col"], thick, cv2.LINE_AA)
        parts.draw(img)
        trail.append(pos.copy())
        trail = trail[-14:]
        for i, p in enumerate(trail):
            k = (i + 1) / len(trail)
            cv2.circle(img, (int(p[0]), int(p[1])), max(2, int(br * k * 0.9)),
                       _bgr(ball_h, 0.6, 0.35 + 0.65 * k), -1, cv2.LINE_AA)
        cv2.circle(img, (int(pos[0]), int(pos[1])), br, (255, 255, 255), -1, cv2.LINE_AA)
        w.write(img)
    w.close()


def strings(path, dur, W, H, seed):
    """Шарик прыгает в круге и при каждом ударе тянет за собой новую цветную нитку."""
    rng = np.random.default_rng(seed)
    cx, cy = W / 2, H / 2
    R = min(W, H) / 2 - 30
    g = 900.0
    w = _Writer(path, W, H)
    dt = 1.0 / (FPS * SUB)

    def reset():
        return (np.array([cx + rng.uniform(-60, 60), cy - R * 0.4]), np.array([rng.uniform(-250, 250), 0.0]),
                [], 12.0, rng.random())

    pos, vel, anchors, br, h0 = reset()
    for _ in range(int(dur * FPS) + 2):
        for _ in range(SUB):
            vel[1] += g * dt
            pos = pos + vel * dt
            d = pos - (cx, cy)
            dist = float(np.hypot(*d))
            if dist + br > R:
                n = d / dist
                vn = vel @ n
                if vn > 0:
                    vel -= 2 * vn * n
                    sp = float(np.hypot(*vel))
                    vel *= min(max(sp * 1.01, 600), 1150) / max(sp, 1e-6)
                    anchors.append((cx + n[0] * R, cy + n[1] * R, _bgr(h0 + len(anchors) * 0.023)))
                    br = min(br + 0.7, 70)
                pos = np.array([cx, cy]) + n * (R - br - 0.5)
        if len(anchors) > 110 or br >= 70:
            pos, vel, anchors, br, h0 = reset()
        img = np.zeros((H, W, 3), np.uint8)
        img[:] = (10, 6, 6)
        for ax, ay, col in anchors:
            cv2.line(img, (int(ax), int(ay)), (int(pos[0]), int(pos[1])), col, 2, cv2.LINE_AA)
        cv2.circle(img, (int(cx), int(cy)), int(R), (230, 230, 230), 4, cv2.LINE_AA)
        cv2.circle(img, (int(pos[0]), int(pos[1])), int(br), _bgr(h0 + len(anchors) * 0.023), -1, cv2.LINE_AA)
        cv2.circle(img, (int(pos[0]), int(pos[1])), int(br), (255, 255, 255), 3, cv2.LINE_AA)
        w.write(img)
    w.close()


def _txt(img, txt, c, scale, col, th=2):
    (tw, tht), _ = cv2.getTextSize(txt, cv2.FONT_HERSHEY_DUPLEX, scale, th)
    org = (int(c[0] - tw / 2), int(c[1] + tht / 2))
    cv2.putText(img, txt, org, cv2.FONT_HERSHEY_DUPLEX, scale, (0, 0, 0), th + 4, cv2.LINE_AA)
    cv2.putText(img, txt, org, cv2.FONT_HERSHEY_DUPLEX, scale, col, th, cv2.LINE_AA)


def _flash(img, k):
    if k > 0:
        img[:] = cv2.addWeighted(img, 1.0, np.full_like(img, 255), 0.6 * min(1.0, k), 0)


def multiply(path, dur, W, H, seed):
    """Каждый удар о стенку рождает новый шарик. Шарики толкаются; когда круг забит под завязку — он лопается."""
    rng = np.random.default_rng(seed)
    cx, cy = W / 2, H / 2
    R = min(W, H) / 2 - 30
    g = 800.0
    w = _Writer(path, W, H)
    dt = 1.0 / (FPS * SUB)
    parts = _Particles(7)
    st = {}

    def reset():
        st.update(hue=rng.random(), boom=None, flash=0.0, br=float(rng.choice([15, 17, 19])))
        st["full"] = 0.74  # такая доля круга занята шариками — места нет, БУМ
        P = np.array([[cx, cy - R * 0.4]])
        V = np.array([[rng.uniform(-300, 300), 0.0]])
        Hh = np.array([st["hue"]])
        return P, V, Hh

    P, V, Hh = reset()
    hue_spin = rng.uniform(0.002, 0.006)
    t = 0.0
    c = np.array([cx, cy])
    for f in range(int(dur * FPS) + 2):
        for _ in range(SUB):
            t += dt
            br = st["br"]
            V[:, 1] += g * dt
            P += V * dt
            if st["boom"] is None:
                d = P - c
                dist = np.hypot(d[:, 0], d[:, 1]) + 1e-6
                n = d / dist[:, None]
                hit = dist + br > R
                if hit.any():
                    vn = (V * n).sum(1)
                    out = hit & (vn > 0)
                    V[out] -= 2 * vn[out, None] * n[out]
                    sp = np.hypot(V[out, 0], V[out, 1]) + 1e-6
                    V[out] *= (np.clip(sp, 450, 950) / sp)[:, None]
                    P[hit] = c + n[hit] * (R - br - 0.5)
                    # каждый удар — новый шарик (рождается у стенки, летит внутрь)
                    idx = np.nonzero(out)[0][:6]
                    if len(idx):
                        a = rng.uniform(-0.9, 0.9, len(idx))
                        nv = np.stack([V[idx, 0] * np.cos(a) - V[idx, 1] * np.sin(a),
                                       V[idx, 0] * np.sin(a) + V[idx, 1] * np.cos(a)], 1)
                        np_ = P[idx] - n[idx] * br * 2.1
                        P = np.vstack([P, np_])
                        V = np.vstack([V, nv])
                        Hh = np.concatenate([Hh, Hh[idx] + rng.uniform(0.01, 0.05, len(idx))])
                # шарики толкаются друг с другом
                if len(P) > 1:
                    D = P[None, :, :] - P[:, None, :]
                    dd = np.hypot(D[..., 0], D[..., 1])
                    np.fill_diagonal(dd, 1e9)
                    ov = (2 * br - dd)
                    i, j = np.nonzero(np.triu(ov > 0, 1))
                    if len(i):
                        nn = D[i, j] / dd[i, j, None]
                        push = ov[i, j, None] * 0.5 * nn
                        np.add.at(P, i, -push)
                        np.add.at(P, j, push)
                        rel = ((V[j] - V[i]) * nn).sum(1)
                        m = rel < 0
                        imp = (rel[m, None] * nn[m]) * 0.9
                        np.add.at(V, i[m], imp)
                        np.add.at(V, j[m], -imp)
                if len(P) * br * br / (R * R) >= st["full"]:
                    st["boom"] = t  # места нет — круг лопается
                    st["flash"] = 1.0
                    d = P - c
                    dist = np.hypot(d[:, 0], d[:, 1]) + 1
                    sp = rng.uniform(500, 1400, len(P))
                    V = d / dist[:, None] * sp[:, None]
                    V[:, 1] -= 300
                    pts = [(cx + R * math.cos(a), cy + R * math.sin(a), math.cos(a), math.sin(a))
                           for a in np.linspace(0, 2 * math.pi, 120, endpoint=False)]
                    parts.burst(pts, (240, 240, 240), rng, (200, 800))
            parts.step(dt, g)
            st["flash"] = max(0.0, st["flash"] - dt * 2.5)
        if st["boom"] is not None and t - st["boom"] > 1.4:
            P, V, Hh = reset()
        img = np.zeros((H, W, 3), np.uint8)
        img[:] = (12, 8, 8)
        br = int(st["br"])
        if st["boom"] is None:
            fill = min(1.0, len(P) * st["br"] ** 2 / (R * R) / st["full"])
            col = (int(240 - 160 * fill), int(240 - 190 * fill), 240)  # круг краснеет к взрыву
            cv2.circle(img, (int(cx), int(cy)), int(R), col, 4 + int(5 * fill), cv2.LINE_AA)
        for (x, y), hh in zip(P, Hh):
            cv2.circle(img, (int(x), int(y)), br, _bgr(hh + f * hue_spin), -1, cv2.LINE_AA)
        parts.draw(img)
        if st["boom"] is None:
            _txt(img, str(len(P)), (cx, cy - R * 0.55), 2.0, (255, 255, 255), 4)
        _flash(img, st["flash"])
        w.write(img)
    w.close()


def hexagon(path, dur, W, H, seed):
    """Шарик скачет во вращающемся шестиугольнике; с каждым ударом растёт и меняет цвет, потом начинается заново."""
    rng = np.random.default_rng(seed)
    cx, cy = W / 2, H / 2
    R = min(W, H) / 2 - 40
    g = 1100.0
    spin = rng.uniform(0.4, 0.9) * (1 if rng.random() < 0.5 else -1)
    sides = int(rng.choice([5, 6, 6, 7, 8]))
    w = _Writer(path, W, H)
    dt = 1.0 / (FPS * SUB)

    parts = _Particles(7)
    fx = {"flash": 0.0, "dead": None}
    t = 0.0

    def reset():
        nonlocal sides, spin, g
        sides = int(rng.choice([3, 4, 5, 6, 7, 8, 12]))  # каждый раунд — другая фигура
        spin = rng.uniform(0.4, 1.0) * (1 if rng.random() < 0.5 else -1)
        g = rng.uniform(900, 1300)
        return np.array([cx, cy - R * 0.3]), np.array([rng.uniform(-300, 300), 0.0]), 16.0, rng.random(), []

    pos, vel, br, h0, trail = reset()
    rot = 0.0
    bounces = 0
    for f in range(int(dur * FPS) + 2):
        for _ in range(SUB):
            t += dt
            parts.step(dt, 600)
            fx["flash"] = max(0.0, fx["flash"] - dt * 2.5)
            if fx["dead"] is not None:
                continue
            rot += spin * dt
            vel[1] += g * dt
            pos = pos + vel * dt
            # проверка сторон многоугольника
            for k in range(sides):
                a0 = rot + 2 * math.pi * k / sides
                a1 = rot + 2 * math.pi * (k + 1) / sides
                p0 = np.array([cx + R * math.cos(a0), cy + R * math.sin(a0)])
                p1 = np.array([cx + R * math.cos(a1), cy + R * math.sin(a1)])
                e = p1 - p0
                n = np.array([e[1], -e[0]]) / np.hypot(*e)
                if (np.array([cx, cy]) - p0) @ n < 0:
                    n = -n
                d = (pos - p0) @ n
                if d < br:
                    vn = vel @ n
                    if vn < 0:
                        # стенка движется: добавляем её скорость, чтобы удар «подкидывал»
                        wall_v = spin * np.array([-(pos[1] - cy), pos[0] - cx])
                        vel = vel - 2 * vn * n + 0.15 * wall_v
                        sp = float(np.hypot(*vel))
                        vel *= min(max(sp, 650), 1300) / max(sp, 1e-6)
                        br = min(br + 5.0, R * math.cos(math.pi / sides))
                        bounces += 1
                    pos = pos + n * (br - d + 0.5)
        if fx["dead"] is None and br >= R * math.cos(math.pi / sides) * 0.96:  # шарик упёрся во все стенки
            fx["dead"] = t  # БУМ: шарик лопается, стенки разлетаются
            fx["flash"] = 1.0
            col = _bgr(h0 + bounces * 0.03)
            parts.burst([(pos[0], pos[1], math.cos(a), math.sin(a)) for a in np.linspace(0, 2 * math.pi, 160)],
                        col, rng, (300, 1400))
            edge = []
            for k in range(sides):
                a0 = rot + 2 * math.pi * k / sides
                a1 = rot + 2 * math.pi * (k + 1) / sides
                for u in np.linspace(0, 1, 14):
                    ang = a0 + (a1 - a0) * u
                    edge.append((cx + R * math.cos(ang), cy + R * math.sin(ang), math.cos(ang), math.sin(ang)))
            parts.burst(edge, _bgr(h0 + 0.5, 0.5, 1.0), rng, (150, 600))
        if fx["dead"] is not None and t - fx["dead"] > 1.2:
            fx["dead"] = None
            bounces = 0
            pos, vel, br, h0, trail = reset()
        img = np.zeros((H, W, 3), np.uint8)
        img[:] = (14, 9, 9)
        if fx["dead"] is not None:
            parts.draw(img)
            _flash(img, fx["flash"])
            w.write(img)
            continue
        pts = np.array([[cx + R * math.cos(rot + 2 * math.pi * k / sides), cy + R * math.sin(rot + 2 * math.pi * k / sides)]
                        for k in range(sides)], np.int32)
        cv2.polylines(img, [pts], True, _bgr(h0 + 0.5, 0.5, 1.0), 6, cv2.LINE_AA)
        trail.append((pos.copy(), br))
        trail = trail[-10:]
        for i, (p, r) in enumerate(trail):
            k = (i + 1) / len(trail)
            cv2.circle(img, (int(p[0]), int(p[1])), max(2, int(r * k)), _bgr(h0 + bounces * 0.03, 0.7, 0.3 + 0.5 * k), -1, cv2.LINE_AA)
        cv2.circle(img, (int(pos[0]), int(pos[1])), int(br), _bgr(h0 + bounces * 0.03), -1, cv2.LINE_AA)
        cv2.circle(img, (int(pos[0]), int(pos[1])), int(br), (255, 255, 255), 3, cv2.LINE_AA)
        if bounces:
            _txt(img, str(bounces), (pos[0], pos[1]), 0.6 + br / 70, (255, 255, 255), 2 + int(br / 50))
        w.write(img)
    w.close()


def _gradient(W, H, h0, rng):
    """Переливающаяся «стеклянная» заливка: 2 цвета по диагонали + мягкие пятна."""
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    a = rng.uniform(0, math.pi)
    k = ((xx * math.cos(a) + yy * math.sin(a)) / (W + H) + 0.5).clip(0, 1)[..., None]
    c1 = np.array(_bgr(h0, 0.65, 0.75), np.float32)
    c2 = np.array(_bgr(h0 + rng.uniform(0.2, 0.4), 0.65, 0.75), np.float32)
    img = c1 * (1 - k) + c2 * k
    return img.clip(0, 255).astype(np.uint8)


# ---------------------------------------------------------------- стекло

def glass(path, dur, W, H, seed):
    """Правая половина круга — стекло. Снизу полукольца-дорожки, в стекле спрятаны множители xN.
    Шарики крошат стекло; добрался до xN — шарик размножается, а множитель растёт. Стекло кончилось — БУМ."""
    rng = np.random.default_rng(seed)
    SUB = 3
    dt = 1.0 / (FPS * SUB)
    cx, cy = W / 2, H / 2
    R = min(W, H) / 2 - 28
    c = np.array([cx, cy])
    g = 950.0
    br = 13
    parts = _Particles(5)
    w = _Writer(path, W, H)
    rails = [R * (0.22 + 0.13 * k) for k in range(6)]  # полукольца снизу
    RW = 4  # толщина дорожки
    st = {"round": 0}

    def new_round():
        st["round"] += 1
        h0 = rng.random()
        mask = np.zeros((H, W), np.uint8)
        cv2.ellipse(mask, (int(cx), int(cy)), (int(R - 3), int(R - 3)), 0, -90, 90, 255, -1)
        grad_a, grad_b = _gradient(W, H, h0, rng), _gradient(W, H, h0 + 0.5, rng)
        # множители: по одному в каждом канале справа + один внизу по центру
        toks = []
        for k in range(len(rails) - 1):
            rr = (rails[k] + rails[k + 1]) / 2
            ang = math.radians(rng.uniform(20, 60))
            toks.append({"p": c + rr * np.array([math.cos(ang), math.sin(ang)]), "n": 2 + k, "glow": 0.0})
        rr = (rails[-1] + R) / 2
        toks.append({"p": c + np.array([R * 0.16, rr - 4]), "n": 2, "glow": 0.0})
        st.update(h0=h0, mask=mask, total=int((mask > 0).sum()), ga=grad_a, gb=grad_b, toks=toks,
                  boom=None, flash=0.6, shake=0.0, t0=st.get("now", 0.0))

    new_round()
    P = np.zeros((0, 2))
    V = np.zeros((0, 2))
    HUE = np.zeros(0)
    CD = np.zeros((0, len(st["toks"])))  # чтобы один шарик не размножался об один множитель 100 раз подряд
    spawn_t = 0.0
    t = 0.0
    ang12 = np.linspace(0, 2 * math.pi, 12, endpoint=False)
    ring = np.stack([np.cos(ang12), np.sin(ang12)], 1)

    def add(pos, vel, hue):
        nonlocal P, V, HUE, CD
        P = np.vstack([P, pos])
        V = np.vstack([V, vel])
        HUE = np.concatenate([HUE, hue])
        CD = np.vstack([CD, np.full((len(pos), len(st["toks"])), 0.6)])

    for f in range(int(dur * FPS) + 2):
        for _ in range(SUB):
            t += dt
            st["now"] = t
            spawn_t += dt
            if st["boom"] is None and (len(P) == 0 or (spawn_t > 1.5 and len(P) < 6)):
                spawn_t = 0
                add(np.array([[cx - 8, cy - R + 20]]), np.array([[rng.uniform(80, 320) * rng.choice([-1, 1, 1]), 60.0]]),
                    np.array([rng.random()]))
            if len(P) == 0:
                continue
            V[:, 1] += g * dt
            P += V * dt
            CD = np.maximum(CD - dt, 0)
            # стенка круга
            d = P - c
            dist = np.hypot(d[:, 0], d[:, 1]) + 1e-6
            n = d / dist[:, None]
            hit = dist + br > R
            if hit.any():
                vn = (V * n).sum(1)
                o = hit & (vn > 0)
                V[o] -= 2 * vn[o, None] * n[o]
                P[hit] = c + n[hit] * (R - br - 0.5)
            # полукольца (только нижняя половина)
            d = P - c
            dist = np.hypot(d[:, 0], d[:, 1]) + 1e-6
            n = d / dist[:, None]
            low = P[:, 1] > cy
            for rr in rails:
                gap = dist - rr
                hit = low & (np.abs(gap) < br + RW / 2)
                if hit.any():
                    s = np.sign(gap[hit])
                    s[s == 0] = 1
                    nn = n[hit] * s[:, None]
                    vn = (V[hit] * nn).sum(1)
                    Vh = V[hit]
                    Vh[vn < 0] -= 2 * vn[vn < 0, None] * nn[vn < 0]
                    V[hit] = Vh
                    P[hit] = c + n[hit] * (rr + s[:, None] * (br + RW / 2 + 0.5))
                for ex in (cx - rr, cx + rr):  # кончики дорожек
                    e = P - (ex, cy)
                    de = np.hypot(e[:, 0], e[:, 1]) + 1e-6
                    hit = de < br + RW
                    if hit.any():
                        nn = e[hit] / de[hit, None]
                        vn = (V[hit] * nn).sum(1)
                        Vh = V[hit]
                        Vh[vn < 0] -= 2 * vn[vn < 0, None] * nn[vn < 0]
                        V[hit] = Vh
                        P[hit] = np.array([ex, cy]) + nn * (br + RW + 0.5)
            # стекло: проверяем 12 точек по краю шарика
            if st["boom"] is None:
                pts = (P[:, None, :] + ring[None] * (br + 1)).astype(int)
                pts[..., 0] = pts[..., 0].clip(0, W - 1)
                pts[..., 1] = pts[..., 1].clip(0, H - 1)
                touch = st["mask"][pts[..., 1], pts[..., 0]] > 0
                hitb = np.nonzero(touch.any(1))[0]
                for i in hitb[:40]:
                    nn = -(ring[touch[i]].mean(0))
                    ln = math.hypot(*nn)
                    if ln < 1e-3:
                        continue
                    nn /= ln
                    vn = V[i] @ nn
                    if vn < 0:
                        V[i] -= 2 * vn * nn
                    cp = P[i] - nn * (br + 2)
                    # откалываем кусок неровной формы
                    k = int(rng.integers(5, 9))
                    rad = br * rng.uniform(1.3, 2.8, k)
                    an = np.sort(rng.uniform(0, 2 * math.pi, k))
                    poly = (cp + np.stack([np.cos(an) * rad, np.sin(an) * rad], 1)).astype(np.int32)
                    cv2.fillPoly(st["mask"], [poly], 0)
                    col = tuple(int(x) for x in st["ga"][int(min(H - 1, max(0, cp[1]))), int(min(W - 1, max(0, cp[0])))])
                    parts.burst([(cp[0], cp[1], -nn[0], -nn[1])] * 5, col, rng, (60, 260))
                    P[i] += nn * 1.5
                    st["shake"] = 0.4
            # множители
            if st["boom"] is None:
                for j, tk in enumerate(st["toks"]):
                    e = P - tk["p"]
                    de = np.hypot(e[:, 0], e[:, 1])
                    near = np.nonzero((de < br + 22) & (CD[:, j] <= 0))[0]
                    if not len(near):
                        continue
                    i = near[0]
                    CD[i, j] = 0.8
                    m = min(tk["n"] - 1, max(0, 170 - len(P)))
                    if m > 0:
                        a = rng.uniform(0, 2 * math.pi, m)
                        sp = rng.uniform(350, 700, m)
                        pos = tk["p"] + np.stack([np.cos(a), np.sin(a)], 1) * (22 + br + 2)
                        add(pos, np.stack([np.cos(a) * sp, np.sin(a) * sp], 1), HUE[i] + rng.uniform(-0.05, 0.05, m))
                        CD[-m:, j] = 0.8
                    tk["n"] += 1
                    tk["glow"] = 1.0
            # скорость держим «бодрой»
            sp = np.hypot(V[:, 0], V[:, 1]) + 1e-6
            V *= (np.clip(sp, 380, 1250) / sp)[:, None]
            parts.step(dt, g)
            for tk in st["toks"]:
                tk["glow"] = max(0.0, tk["glow"] - dt * 3)
            st["flash"] = max(0.0, st["flash"] - dt * 2.5)
            st["shake"] = max(0.0, st["shake"] - dt * 3)
            left = (st["mask"][::4, ::4] > 0).sum() * 16
            if st["boom"] is None and (left < st["total"] * 0.04 or (left < st["total"] * 0.3 and t - st["t0"] > 40)
                                       or t - st["t0"] > 60):
                st["boom"] = t  # стекло всё — БУМ
                st["flash"] = 1.0
                ys, xs = np.nonzero(st["mask"][::12, ::12])
                parts.burst([(x * 12, y * 12, rng.uniform(-1, 1), rng.uniform(-1, 1)) for x, y in zip(xs, ys)],
                            (255, 255, 255), rng, (200, 700))
                d = P - c
                dist = np.hypot(d[:, 0], d[:, 1]) + 1
                V = d / dist[:, None] * rng.uniform(600, 1400, len(P))[:, None]
            if st["boom"] is not None and t - st["boom"] > 1.6:
                new_round()
                P, V, HUE, CD = np.zeros((0, 2)), np.zeros((0, 2)), np.zeros(0), np.zeros((0, len(st["toks"])))
        # ---- кадр ----
        img = np.zeros((H, W, 3), np.uint8)
        img[:] = (40, 14, 8)
        ph = 0.5 + 0.5 * math.sin(t * 0.7)
        grad = cv2.addWeighted(st["ga"], ph, st["gb"], 1 - ph, 0)
        m = st["mask"] > 0
        img[m] = (img[m] * 0.25 + grad[m] * 0.75).astype(np.uint8)
        edge = cv2.morphologyEx(st["mask"], cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)) > 0
        img[edge] = (230, 230, 255)
        for k, rr in enumerate(rails):
            cv2.ellipse(img, (int(cx), int(cy)), (int(rr), int(rr)), 0, 0, 180, _bgr(st["h0"] + k * 0.09, 0.6, 1.0), RW, cv2.LINE_AA)
        for k in range(36):  # радужная окантовка круга
            cv2.ellipse(img, (int(cx), int(cy)), (int(R), int(R)), 0, k * 10, k * 10 + 11, _bgr(st["h0"] + k / 36, 0.55, 1.0), 4, cv2.LINE_AA)
        tri = np.array([[cx - 12, cy - R - 4], [cx + 12, cy - R - 4], [cx, cy - R + 12]], np.int32)
        cv2.fillPoly(img, [tri], (255, 230, 120), cv2.LINE_AA)
        for tk in st["toks"]:
            rr = int(22 * (1 + 0.25 * tk["glow"]))
            p = (int(tk["p"][0]), int(tk["p"][1]))
            cv2.circle(img, p, rr + 4, _bgr(st["h0"] + 0.15, 0.6, 0.6 + 0.4 * tk["glow"]), -1, cv2.LINE_AA)
            cv2.circle(img, p, rr, (255, 255, 255), 2, cv2.LINE_AA)
            _txt(img, f"x{tk['n']}", p, 0.55 if tk["n"] < 10 else 0.5, (255, 255, 255), 1)
        parts.draw(img)
        for (x, y), hh in zip(P, HUE):
            cv2.circle(img, (int(x), int(y)), br, _bgr(hh, 0.7, 1.0), -1, cv2.LINE_AA)
            cv2.circle(img, (int(x), int(y)), br, (255, 255, 255), 1, cv2.LINE_AA)
        if st["boom"] is None:
            _txt(img, str(len(P)), (cx - R * 0.5, cy - R * 0.45), 1.3, (255, 255, 255), 2)
        _flash(img, st["flash"])
        w.write(img)
    w.close()


# ---------------------------------------------------------------- спираль-дробилка

def spiral(path, dur, W, H, seed):
    """Спираль, плотно набитая мелкими шариками. Большие белые шары летают и крошат их. В центре крутится кристалл."""
    rng = np.random.default_rng(seed)
    SUB = 3
    dt = 1.0 / (FPS * SUB)
    cx, cy = W / 2, H / 2
    R = min(W, H) / 2 - 20
    c = np.array([cx, cy])
    parts = _Particles(4)
    w = _Writer(path, W, H)
    st = {}

    def new_round():
        turns = rng.uniform(3.6, 5.0)
        a0 = R * 0.1
        tmax = 2 * math.pi * turns
        b = (R * 0.88 - a0) / tmax
        col = _bgr(rng.random(), 0.75, 1.0)
        cell_r = 6.5
        # клетки по гексагональной сетке, только внутри коридора спирали
        step = cell_r * 2.05
        xs = np.arange(cx - R, cx + R, step)
        pts = []
        for j, y in enumerate(np.arange(cy - R, cy + R, step * 0.87)):
            off = step / 2 if j % 2 else 0
            for x in xs + off:
                pts.append((x, y))
        pts = np.array(pts)
        d = pts - c
        rho = np.hypot(d[:, 0], d[:, 1])
        phi = np.mod(np.arctan2(d[:, 1], d[:, 0]), 2 * math.pi)
        kk = np.round((rho - a0 - b * phi) / (2 * math.pi * b))
        arm = a0 + b * (phi + 2 * math.pi * kk)
        kf = np.floor((rho - a0 - b * phi) / (2 * math.pi * b))
        inside = (kf >= 0) & (phi + 2 * math.pi * (kf + 1) <= tmax)
        ok = (np.abs(rho - arm) > cell_r + 4) & inside & (rho > a0 + 20)
        cells = pts[ok]
        st.update(a0=a0, b=b, tmax=tmax, col=col, cells=cells, alive=np.ones(len(cells), bool),
                  total=len(cells), cell_r=cell_r, boom=None, flash=0.5, spin=rng.uniform(1.0, 2.0),
                  rot=rng.uniform(-0.4, 0.4))
        st.update(a0=a0, b=b, tmax=tmax)
        return np.vstack([inject() for _ in range(int(rng.integers(2, 4)))]), None

    def inject():
        """Новый белый шар — прямо во внешний коридор спирали, летит внутрь по витку."""
        th = st["tmax"] - rng.uniform(0.3, 2.5)
        rr = st["a0"] + st["b"] * (th - math.pi)
        p = c + rr * np.array([math.cos(th), math.sin(th)])
        tang = -np.array([-math.sin(th), math.cos(th)])
        return np.concatenate([p, tang * 750])

    def unpack(arr):
        return arr[:, :2].copy(), arr[:, 2:].copy()

    P, V = unpack(new_round()[0])
    br = 18.0
    t = 0.0
    add_t = 0.0
    for f in range(int(dur * FPS) + 2):
        for _ in range(SUB):
            t += dt
            add_t += dt
            if add_t > 6 and len(P) < 7 and st["boom"] is None:
                add_t = 0
                q = inject()
                P = np.vstack([P, q[:2]])
                V = np.vstack([V, q[2:]])
            P += V * dt
            d = P - c
            rho = np.hypot(d[:, 0], d[:, 1]) + 1e-6
            n = d / rho[:, None]
            RB = st["a0"] + st["b"] * st["tmax"] + 2 * br + 14  # граница вплотную к внешнему витку
            out = rho + br > RB
            if out.any():
                vn = (V[out] * n[out]).sum(1)
                Vo = V[out]
                Vo[vn > 0] -= 2 * vn[vn > 0, None] * n[out][vn > 0]
                V[out] = Vo
                P[out] = c + n[out] * (RB - br - 0.5)
            # стенки спирали: ближайший виток по радиусу
            a0, b, tmax = st["a0"], st["b"], st["tmax"]
            phi = np.mod(np.arctan2(d[:, 1], d[:, 0]), 2 * math.pi)
            for dk in (-1, 0, 1):
                kk = np.round((rho - a0 - b * phi) / (2 * math.pi * b)) + dk
                th = phi + 2 * math.pi * kk
                arm = a0 + b * th
                valid = (th >= 0) & (th <= tmax)
                gap = rho - arm
                hit = valid & (np.abs(gap) < br + 3)
                if hit.any():
                    s = np.sign(gap[hit])
                    s[s == 0] = 1
                    nn = n[hit] * s[:, None]
                    vn = (V[hit] * nn).sum(1)
                    Vh = V[hit]
                    Vh[vn < 0] -= 2 * vn[vn < 0, None] * nn[vn < 0]
                    V[hit] = Vh
                    P[hit] = c + n[hit] * (arm[hit] + s * (br + 3.5))[:, None]
            # кристалл в центре
            cr = a0 + 4
            inn = rho < cr + br
            if inn.any():
                vn = (V[inn] * n[inn]).sum(1)
                Vi = V[inn]
                Vi[vn < 0] -= 2 * vn[vn < 0, None] * n[inn][vn < 0]
                V[inn] = Vi
                P[inn] = c + n[inn] * (cr + br + 0.5)
            sp = np.hypot(V[:, 0], V[:, 1]) + 1e-6
            V *= (np.clip(sp, 600, 950) / sp)[:, None]
            # крошим клетки
            if st["boom"] is None:
                al = np.nonzero(st["alive"])[0]
                if len(al):
                    cc = st["cells"][al]
                    for p, v in zip(P, V):
                        e = cc - p
                        hitc = np.hypot(e[:, 0], e[:, 1]) < br + st["cell_r"] + 1
                        if hitc.any():
                            ids = al[hitc]
                            st["alive"][ids] = False
                            for q in st["cells"][ids][:6]:
                                dv = (q - p) / max(1.0, float(np.hypot(*(q - p))))
                                parts.burst([(q[0], q[1], dv[0], dv[1])] * 2, st["col"], rng, (100, 400))
                alive_n = int(st["alive"].sum())
                if alive_n != st.get("last_n"):
                    st["last_n"], st["last_change"] = alive_n, t
                if alive_n < st["total"] * 0.12 or t - st.get("last_change", t) > 3.0:
                    st["boom"] = t
                    st["flash"] = 1.0
                    rest = st["cells"][st["alive"]]
                    parts.burst([(x, y, rng.uniform(-1, 1), rng.uniform(-1, 1)) for x, y in rest], st["col"], rng, (200, 600))
                    st["alive"][:] = False
            parts.step(dt, 500)
            st["flash"] = max(0.0, st["flash"] - dt * 2.5)
            if st["boom"] is not None and t - st["boom"] > 1.5:
                P, V = unpack(new_round()[0])
        img = np.zeros((H, W, 3), np.uint8)
        a0, b, tmax = st["a0"], st["b"], st["tmax"]
        th = np.linspace(0, tmax, 1400)
        sp_pts = np.stack([cx + (a0 + b * th) * np.cos(th), cy + (a0 + b * th) * np.sin(th)], 1).astype(np.int32)
        cells = st["cells"][st["alive"]]
        cr = int(st["cell_r"])
        dark = tuple(int(x * 0.45) for x in st["col"])
        for x, y in cells:
            cv2.circle(img, (int(x), int(y)), cr, dark, -1, cv2.LINE_AA)
            cv2.circle(img, (int(x), int(y)), cr, st["col"], 1, cv2.LINE_AA)
        cv2.polylines(img, [sp_pts], False, (230, 190, 60), 4, cv2.LINE_AA)
        # кристалл
        ang = t * st["spin"]
        pr = a0 * 0.9
        poly = []
        for k in range(6):
            a = ang + k * math.pi / 3
            sq = 1 if k % 2 == 0 else 0.55
            poly.append((cx + pr * sq * math.cos(a), cy + pr * math.sin(a) * (0.8 + 0.2 * math.cos(ang * 1.3))))
        poly = np.array(poly, np.int32)
        for k in range(6):
            cv2.line(img, tuple(poly[k]), tuple(poly[(k + 2) % 6]), _bgr(t * 0.1 + k / 6, 0.7, 1.0), 2, cv2.LINE_AA)
        cv2.polylines(img, [poly], True, _bgr(t * 0.1 + 0.5, 0.5, 1.0), 2, cv2.LINE_AA)
        parts.draw(img)
        for x, y in P:
            cv2.circle(img, (int(x), int(y)), int(br), (255, 255, 255), -1, cv2.LINE_AA)
        _flash(img, st["flash"])
        w.write(img)
    w.close()


# ---------------------------------------------------------------- пила

def painter(path, dur, W, H, seed):
    """Шарик-кисть: прыгает в круге и оставляет радужный след, пока не закрасит всё, потом заново."""
    rng = np.random.default_rng(seed)
    cx, cy = W / 2, H / 2
    R = min(W, H) / 2 - 30
    g = 800.0
    br = 18
    w = _Writer(path, W, H)
    dt = 1.0 / (FPS * SUB)
    canvas = np.zeros((H, W, 3), np.uint8)
    mask = np.zeros((H, W), np.uint8)
    cv2.circle(mask, (int(cx), int(cy)), int(R), 255, -1)
    area = float((mask > 0).sum())

    def reset():
        canvas[:] = (12, 8, 8)
        return np.array([cx, cy - 100.0]), np.array([rng.uniform(-400, 400), 0.0]), rng.random()

    pos, vel, hue = reset()
    prev = pos.copy()
    t = 0.0
    for f in range(int(dur * FPS) + 2):
        for _ in range(SUB):
            t += dt
            vel[1] += g * dt
            pos = pos + vel * dt
            d = pos - (cx, cy)
            dist = float(np.hypot(*d))
            if dist + br > R:
                n = d / dist
                vn = vel @ n
                if vn > 0:
                    vel -= 2 * vn * n
                    tang = np.array([-n[1], n[0]])
                    vel += tang * rng.uniform(-80, 80)
                    sp = float(np.hypot(*vel))
                    vel *= min(max(sp, 700), 1200) / max(sp, 1e-6)
                pos = np.array([cx, cy]) + n * (R - br - 0.5)
            cv2.line(canvas, (int(prev[0]), int(prev[1])), (int(pos[0]), int(pos[1])),
                     _bgr(hue + t * 0.08, 0.8, 1.0), br * 2, cv2.LINE_AA)
            prev = pos.copy()
        if f % 30 == 0:
            filled = float((canvas[:, :, 0] > 20)[mask > 0].sum()) / area
            if filled > 0.93:
                pos, vel, hue = reset()
                prev = pos.copy()
        img = canvas.copy()
        cv2.circle(img, (int(cx), int(cy)), int(R), (240, 240, 240), 4, cv2.LINE_AA)
        cv2.circle(img, (int(pos[0]), int(pos[1])), br, (255, 255, 255), -1, cv2.LINE_AA)
        w.write(img)
    w.close()


def race(path, dur, W, H, seed):
    """Гонка двух шариков в круге с прорезью: кто первым вылетит наружу — тот и победил."""
    rng = np.random.default_rng(seed)
    cx, cy = W / 2, H / 2
    R = min(W, H) / 2 - 60
    g = 900.0
    w = _Writer(path, W, H)
    dt = 1.0 / (FPS * SUB)
    font = cv2.FONT_HERSHEY_DUPLEX

    def reset():
        hues = rng.random()
        return ([[cx - 60, cy, rng.uniform(-300, 0), -200.0, 22.0, hues, 0],
                 [cx + 60, cy, rng.uniform(0, 300), -200.0, 22.0, hues + 0.5, 0]], rng.uniform(0, 360), None, 0)

    balls, rot, winner, wait = reset()
    spin = rng.uniform(40, 70)
    gap = 28.0
    for f in range(int(dur * FPS) + 2):
        for _ in range(SUB):
            if winner is not None:
                break
            rot = (rot + spin * dt) % 360
            for b in balls:
                b[3] += g * dt
                b[0] += b[2] * dt
                b[1] += b[3] * dt
                dx, dy = b[0] - cx, b[1] - cy
                dist = math.hypot(dx, dy)
                if dist + b[4] > R:
                    ang = math.degrees(math.atan2(dy, dx)) % 360
                    if (ang - rot) % 360 < gap:
                        if dist > R + b[4]:
                            winner = b
                        continue
                    nx, ny = dx / dist, dy / dist
                    vn = b[2] * nx + b[3] * ny
                    if vn > 0:
                        b[2] -= 2 * vn * nx
                        b[3] -= 2 * vn * ny
                        b[2] += rng.uniform(-60, 60)
                        sp = math.hypot(b[2], b[3])
                        k = min(max(sp, 600), 1150) / max(sp, 1e-6)
                        b[2] *= k
                        b[3] *= k
                        b[4] = min(b[4] + 1.2, 70)
                        b[6] += 1
                    b[0] = cx + nx * (R - b[4] - 0.5)
                    b[1] = cy + ny * (R - b[4] - 0.5)
            # шарики толкаются между собой
            a, c = balls
            dx, dy = c[0] - a[0], c[1] - a[1]
            dd = math.hypot(dx, dy)
            if 0 < dd < a[4] + c[4]:
                nx, ny = dx / dd, dy / dd
                rel = (c[2] - a[2]) * nx + (c[3] - a[3]) * ny
                if rel < 0:
                    a[2] += rel * nx
                    a[3] += rel * ny
                    c[2] -= rel * nx
                    c[3] -= rel * ny
                over = (a[4] + c[4] - dd) / 2
                a[0] -= nx * over
                a[1] -= ny * over
                c[0] += nx * over
                c[1] += ny * over
        img = np.zeros((H, W, 3), np.uint8)
        img[:] = (12, 8, 8)
        cv2.ellipse(img, (int(cx), int(cy)), (int(R), int(R)), 0, rot + gap, rot + 360, (235, 235, 240), 6, cv2.LINE_AA)
        for i, b in enumerate(balls):
            cv2.circle(img, (int(b[0]), int(b[1])), int(b[4]), _bgr(b[5]), -1, cv2.LINE_AA)
            cv2.putText(img, str(b[6]), (60 if i == 0 else W - 160, 90), font, 2.2, _bgr(b[5]), 3, cv2.LINE_AA)
        if winner is not None:
            wait += 1
            txt = "WIN!"
            (tw, th), _ = cv2.getTextSize(txt, font, 3, 6)
            cv2.putText(img, txt, (int(cx - tw / 2), int(cy + th / 2)), font, 3, _bgr(winner[5]), 6, cv2.LINE_AA)
            if wait > FPS * 1.5:
                balls, rot, winner, wait = reset()
        w.write(img)
    w.close()


GENERATORS = {"rings": rings, "strings": strings, "multiply": multiply, "hexagon": hexagon, "glass": glass, "spiral": spiral,
              "painter": painter, "race": race}


# новые версии по примерам из TikTok (глянец, неон, свечение) заменяют старые
import gen3  # noqa: E402

GENERATORS.update({"rings": gen3.rings, "multiply": gen3.multiply, "hexagon": gen3.hexagon,
                   "glass": gen3.glass, "spiral": gen3.spiral})


def make(path, dur, W, H, seed, kind=None, allowed=None):
    rng = np.random.default_rng(seed)
    if kind is None:
        pool = [k for k in (allowed or GENERATORS) if k in GENERATORS] or list(GENERATORS)
        weights = [2 if k == "rings" else 1 for k in pool]
        kind = rng.choice(pool, p=np.array(weights) / sum(weights))
    GENERATORS[kind](path, dur, W, H, int(seed))
    return str(kind)
