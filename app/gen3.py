"""Залипалки «как в TikTok» по примерам: глянцевые шарики, неоновые линии, свечение."""
import math

import cv2
import numpy as np

from generators import FPS, _Writer, _bgr

# ---------------------------------------------------------------- общие кусочки

_SPRITES = {}


def ball_sprite(r, bgr, glossy=True):
    """Готовая картинка шарика с прозрачностью: объём, тень по краю, блик сверху слева."""
    key = (int(r), tuple(int(c) for c in bgr), glossy)
    if key in _SPRITES:
        return _SPRITES[key]
    R = int(r)
    s = 2 * R + 3
    yy, xx = np.mgrid[0:s, 0:s].astype(np.float32) - (s - 1) / 2
    d = np.sqrt(xx ** 2 + yy ** 2) / R
    a = np.clip((1.0 - d) * R * 0.9 + 0.5, 0, 1)  # мягкий край
    col = np.array(bgr, np.float32)
    if glossy:
        shade = np.clip(1.08 - 0.45 * d ** 2.2, 0.45, 1.1)  # к краю темнее
        img = col[None, None, :] * shade[..., None]
        hx, hy = -0.38 * R, -0.42 * R
        hd = np.sqrt((xx - hx) ** 2 + (yy - hy) ** 2) / (R * 0.42)
        spec = np.clip(1 - hd, 0, 1) ** 1.6 * 0.85
        img = img + (255 - img) * spec[..., None]
    else:
        img = np.broadcast_to(col, (s, s, 3)).copy()
    out = (np.clip(img, 0, 255).astype(np.uint8), a[..., None].astype(np.float32))
    _SPRITES[key] = out
    return out


def blit(img, spr, x, y):
    rgb, a = spr
    s = rgb.shape[0]
    x0, y0 = int(round(x)) - s // 2, int(round(y)) - s // 2
    H, W = img.shape[:2]
    if x0 >= W or y0 >= H or x0 + s <= 0 or y0 + s <= 0:
        return
    sx0, sy0 = max(0, -x0), max(0, -y0)
    sx1, sy1 = s - max(0, x0 + s - W), s - max(0, y0 + s - H)
    reg = img[y0 + sy0:y0 + sy1, x0 + sx0:x0 + sx1]
    aa = a[sy0:sy1, sx0:sx1]
    reg[:] = (reg * (1 - aa) + rgb[sy0:sy1, sx0:sx1] * aa).astype(np.uint8)


class Glow:
    """Слой свечения: рисуем на нём линии, он размывается в четверть размера и добавляется к кадру."""

    def __init__(self, W, H):
        self.W, self.H = W, H
        self.layer = np.zeros((H // 4, W // 4, 3), np.uint8)

    def clear(self):
        self.layer[:] = 0

    def k(self, v):
        return int(round(v / 4))

    def apply(self, img, strength=1.0):
        b = cv2.GaussianBlur(self.layer, (0, 0), 2.2)
        up = cv2.resize(b, (self.W, self.H), interpolation=cv2.INTER_LINEAR)
        cv2.addWeighted(img, 1.0, up, strength, 0, dst=img)


def neon_arc(img, glow, c, r, a0, a1, h0, h1, th=4, sat=0.55, segs=None):
    """Дуга с переливом цвета от h0 к h1 (градусы a0→a1, по часовой в картинке) + свечение."""
    span = a1 - a0
    n = segs or max(6, int(abs(span) / 6))
    for i in range(n):
        s0 = a0 + span * i / n
        s1 = a0 + span * (i + 1) / n + 0.6
        col = _bgr(h0 + (h1 - h0) * i / n, sat, 1.0)
        cv2.ellipse(img, (int(c[0]), int(c[1])), (int(r), int(r)), 0, s0, s1, col, th, cv2.LINE_AA)
        if glow is not None:
            cv2.ellipse(glow.layer, (glow.k(c[0]), glow.k(c[1])), (glow.k(r), glow.k(r)), 0, s0, s1, col,
                        max(1, th // 2 + 1), cv2.LINE_AA)


class Shards:
    """Осколки: маленькие крутящиеся треугольники, падают и гаснут."""

    def __init__(self):
        self.p = np.zeros((0, 2))
        self.v = np.zeros((0, 2))
        self.life = np.zeros(0)
        self.col = np.zeros((0, 3))
        self.ang = np.zeros(0)
        self.size = np.zeros(0)

    def add(self, x, y, n, col, rng, speed=(80, 320), size=(3, 7), dirn=None):
        a = rng.uniform(0, 2 * math.pi, n) if dirn is None else dirn + rng.uniform(-1.0, 1.0, n)
        sp = rng.uniform(*speed, n)
        self.p = np.vstack([self.p, np.column_stack([np.full(n, x), np.full(n, y)])])
        self.v = np.vstack([self.v, np.column_stack([np.cos(a) * sp, np.sin(a) * sp])])
        self.life = np.concatenate([self.life, rng.uniform(0.6, 1.4, n)])
        c = np.array(col, float)[None, :] * rng.uniform(0.75, 1.15, (n, 1))
        self.col = np.vstack([self.col, np.clip(c, 0, 255)])
        self.ang = np.concatenate([self.ang, rng.uniform(0, 6.3, n)])
        self.size = np.concatenate([self.size, rng.uniform(*size, n)])

    def step(self, dt, g):
        if not len(self.life):
            return
        self.v[:, 1] += g * dt
        self.p += self.v * dt
        self.life -= dt
        self.ang += dt * 6
        k = self.life > 0
        self.p, self.v, self.life, self.col, self.ang, self.size = (
            self.p[k], self.v[k], self.life[k], self.col[k], self.ang[k], self.size[k])

    def draw(self, img):
        for (x, y), l, c, a, s in zip(self.p, self.life, self.col, self.ang, self.size):
            k = min(1.0, l)
            pts = np.array([[x + s * math.cos(a + j * 2.1), y + s * math.sin(a + j * 2.1)] for j in range(3)], np.int32)
            cv2.fillPoly(img, [pts], tuple(int(v * k) for v in c), cv2.LINE_AA)


def flash(img, k):
    if k > 0:
        cv2.addWeighted(img, 1.0, np.full_like(img, 255), 0.6 * min(1.0, k), 0, dst=img)


def text(img, txt, c, scale, col, th=2, shadow=True):
    (tw, tht), _ = cv2.getTextSize(txt, cv2.FONT_HERSHEY_DUPLEX, scale, th)
    org = (int(c[0] - tw / 2), int(c[1] + tht / 2))
    if shadow:
        cv2.putText(img, txt, org, cv2.FONT_HERSHEY_DUPLEX, scale, (0, 0, 0), th + 3, cv2.LINE_AA)
    cv2.putText(img, txt, org, cv2.FONT_HERSHEY_DUPLEX, scale, col, th, cv2.LINE_AA)


PALETTE = [(40, 200, 250), (230, 200, 40), (230, 60, 150), (70, 220, 90), (150, 70, 240), (60, 80, 240),
           (240, 120, 50), (60, 160, 255)]  # BGR: жёлтый, голубой, фиолетовый, зелёный, розовый, красный, синий, оранжевый


# ---------------------------------------------------------------- шарик в кольцах (спираль из колец)

def rings(path, dur, W, H, seed):
    """Много тонких колец с большими прорезями лесенкой — получается спираль. Маленький шарик с хвостом
    выбивается наружу; пройденное кольцо рассыпается пылью. Шарик понемногу растёт."""
    rng = np.random.default_rng(seed)
    SUB = 4
    dt = 1.0 / (FPS * SUB)
    cx, cy = W / 2, H / 2
    c = np.array([cx, cy])
    maxR = min(W, H) / 2 - 20
    g = 900.0
    glow = Glow(W, H)
    dust = Shards()
    w = _Writer(path, W, H)
    st = {}

    def new_level():
        style = rng.choice(["teal", "violet", "teal"])
        n = int(rng.integers(20, 27))
        minR = maxR * rng.uniform(0.3, 0.38)
        step = (maxR - minR) / (n - 1)
        base = rng.uniform(0, 360)
        shift = rng.uniform(7, 13) * rng.choice([-1, 1])
        spd = rng.uniform(40, 70) * rng.choice([-1, 1])
        gap = rng.uniform(95, 135) if style == "teal" else rng.uniform(20, 32)
        if style == "violet":
            shift = rng.uniform(15, 40) * rng.choice([-1, 1])
        st.update(style=style, rings=[{"r": minR + k * step, "rot": (base + k * shift) % 360, "alive": True}
                                      for k in range(n)],
                  spd=spd, gap=gap, th=max(3, int(step * 0.55)), br=6.0, flash=0.4)

    new_level()
    pos = c + rng.uniform(-20, 20, 2)
    vel = np.array([rng.uniform(-250, 250), -150.0])
    trail = []
    t = 0.0
    for f in range(int(dur * FPS) + 2):
        for _ in range(SUB):
            t += dt
            for r in st["rings"]:
                r["rot"] = (r["rot"] + st["spd"] * dt) % 360
            vel[1] += g * dt
            pos = pos + vel * dt
            d = pos - c
            dist = float(np.hypot(*d))
            alive = [r for r in st["rings"] if r["alive"]]
            br = st["br"]
            if alive:
                ring = alive[0]
                inner = ring["r"] - st["th"] / 2
                if dist + br > inner:
                    ang = math.degrees(math.atan2(d[1], d[0])) % 360
                    local = (ang - ring["rot"]) % 360
                    if local < st["gap"]:
                        if dist > ring["r"]:
                            ring["alive"] = False  # прошёл — кольцо рассыпается
                            st["br"] = min(16.0, st["br"] + 0.25)
                            col = (230, 225, 210) if st["style"] == "teal" else (255, 150, 150)
                            for a in np.linspace(0, 2 * math.pi, 40, endpoint=False):
                                dust.add(cx + ring["r"] * math.cos(a), cy + ring["r"] * math.sin(a), 2, col, rng,
                                         (20, 140), (1.5, 3))
                    else:
                        n = d / max(dist, 1e-6)
                        vn = vel @ n
                        if vn > 0:
                            vel -= 2 * vn * n
                            vel += np.array([-n[1], n[0]]) * rng.uniform(-50, 50)
                            sp = float(np.hypot(*vel))
                            vel *= min(max(sp, 520), 1000) / max(sp, 1e-6)
                        pos = c + n * (inner - br - 0.5)
            elif dist > maxR + 60:
                new_level()
                pos = c.copy()
                vel = np.array([rng.uniform(-250, 250), -200.0])
                trail = []
            dust.step(dt, 60)
            st["flash"] = max(0.0, st["flash"] - dt * 2)
        img = np.zeros((H, W, 3), np.uint8)
        glow.clear()
        gap = st["gap"]
        for k, r in enumerate(st["rings"]):
            if not r["alive"]:
                continue
            a0, a1 = r["rot"] + gap, r["rot"] + 360
            if st["style"] == "teal":
                # у прорези — белое, дальше — бирюзовое (как в примере)
                n = 14
                for i in range(n):
                    s0 = a0 + (a1 - a0) * i / n
                    s1 = a0 + (a1 - a0) * (i + 1) / n + 0.5
                    kk = min(1.0, i / 5)
                    col = (int(255 - 75 * kk), int(255 - 75 * kk), int(255 - 175 * kk))
                    cv2.ellipse(img, (int(cx), int(cy)), (int(r["r"]), int(r["r"])), 0, s0, s1, col, st["th"], cv2.LINE_AA)
            else:
                col = (255, 120, 120)
                cv2.ellipse(img, (int(cx), int(cy)), (int(r["r"]), int(r["r"])), 0, a0, a1, col, st["th"], cv2.LINE_AA)
                cv2.ellipse(glow.layer, (glow.k(cx), glow.k(cy)), (glow.k(r["r"]), glow.k(r["r"])), 0, a0, a1,
                            (255, 110, 120), 1, cv2.LINE_AA)
        glow.apply(img, 0.9)
        dust.draw(img)
        trail.append(pos.copy())
        trail = trail[-12:]
        br = st["br"]
        for i in range(len(trail) - 1):  # хвост кометы: оранжевый → розовый
            k = (i + 1) / len(trail)
            col = (int(60 + 120 * k), int(150 - 40 * k), 255)
            cv2.line(img, tuple(trail[i].astype(int)), tuple(trail[i + 1].astype(int)), col,
                     max(1, int(br * 1.6 * k)), cv2.LINE_AA)
        blit(img, ball_sprite(br, (230, 110, 230)), pos[0], pos[1])
        flash(img, st["flash"] * 0.5)
        w.write(img)
    w.close()


# ---------------------------------------------------------------- размножение (глянцевые шарики, дуги)

def multiply(path, dur, W, H, seed):
    """Как в примере: белый круг, в центре крутятся серые дуги. Шарик ударился о стенку — раздвоился.
    Шарики толкаются, круг набивается под завязку и лопается."""
    rng = np.random.default_rng(seed)
    SUB = 3
    dt = 1.0 / (FPS * SUB)
    cx, cy = W / 2, H / 2
    R = min(W, H) / 2 - 16
    c = np.array([cx, cy])
    g = 750.0
    br = 13.0
    AW = 12.0
    shards = Shards()
    w = _Writer(path, W, H)
    st = {}

    def new_round():
        ra = R * rng.uniform(0.27, 0.33)
        shape = rng.choice(["S", "8", "CC"])
        if shape == "S":
            arcs = [((0, -ra), -150, 90, ra), ((0, ra), 30, 270, ra)]
        elif shape == "8":
            arcs = [((0, -ra), -60, 240, ra), ((0, ra), 120, 420, ra)]
        else:
            arcs = [((-ra, 0), -150, 150, ra), ((ra, 0), 30, 330, ra)]
        cols = rng.permutation(len(PALETTE))[:int(rng.integers(3, 6))]
        st.update(arcs=arcs, rot=rng.uniform(0, 6.3), spin=rng.uniform(0.5, 0.9) * rng.choice([-1, 1]),
                  boom=None, flash=0.4, cols=[PALETTE[i] for i in cols], full=0.66)
        n = len(st["cols"])
        a = rng.uniform(0, 2 * math.pi, n)
        P = c + np.column_stack([np.cos(a), np.sin(a)]) * R * 0.7
        V = rng.uniform(-300, 300, (n, 2))
        return P, V, np.arange(n), np.zeros(n)

    def geom():
        out = []
        cr, sr = math.cos(st["rot"]), math.sin(st["rot"])
        for (ox, oy), a1, a2, ra in st["arcs"]:
            ac = c + np.array([ox * cr - oy * sr, ox * sr + oy * cr])
            out.append((ac, math.radians(a1) + st["rot"], math.radians(a2) + st["rot"], ra))
        return out

    P, V, F, CD = new_round()
    t = 0.0
    for f in range(int(dur * FPS) + 2):
        for _ in range(SUB):
            t += dt
            st["rot"] += st["spin"] * dt
            V[:, 1] += g * dt
            P += V * dt
            CD = np.maximum(CD - dt, 0)
            if st["boom"] is None:
                d = P - c
                dist = np.hypot(d[:, 0], d[:, 1]) + 1e-6
                n = d / dist[:, None]
                hit = dist + br > R
                if hit.any():
                    vn = (V * n).sum(1)
                    o = hit & (vn > 0)
                    V[o] -= 2 * vn[o, None] * n[o]
                    sp = np.hypot(V[o, 0], V[o, 1]) + 1e-6
                    V[o] *= (np.clip(sp, 450, 950) / sp)[:, None]
                    P[hit] = c + n[hit] * (R - br - 0.5)
                    idx = np.nonzero(o & (CD <= 0))[0][:5]  # раздвоение
                    if len(idx):
                        a = rng.uniform(0.35, 0.8, len(idx)) * rng.choice([-1, 1], len(idx))
                        nv = np.column_stack([V[idx, 0] * np.cos(a) - V[idx, 1] * np.sin(a),
                                              V[idx, 0] * np.sin(a) + V[idx, 1] * np.cos(a)])
                        tang = np.column_stack([-n[idx, 1], n[idx, 0]])
                        P = np.vstack([P, P[idx] - n[idx] * br * 1.3 + tang * br])
                        P[idx] -= tang * br
                        V = np.vstack([V, nv])
                        F = np.concatenate([F, F[idx]])
                        CD[idx] = 1.1
                        CD = np.concatenate([CD, np.full(len(idx), 1.1)])
                for ac, a1, a2, ra in geom():  # дуги
                    e = P - ac
                    de = np.hypot(e[:, 0], e[:, 1]) + 1e-6
                    ang = np.mod(np.arctan2(e[:, 1], e[:, 0]) - a1, 2 * math.pi)
                    on = ang <= (a2 - a1)
                    gap = de - ra
                    hit = on & (np.abs(gap) < br + AW)
                    if hit.any():
                        s = np.sign(gap[hit])
                        s[s == 0] = 1
                        nn = e[hit] / de[hit, None] * s[:, None]
                        wall_v = st["spin"] * np.column_stack([-(P[hit, 1] - cy), P[hit, 0] - cx])
                        rel = V[hit] - wall_v
                        vn = (rel * nn).sum(1)
                        m = vn < 0
                        rel[m] -= 2 * vn[m, None] * nn[m]
                        V[hit] = rel + wall_v
                        P[hit] = ac + e[hit] / de[hit, None] * (ra + s[:, None] * (br + AW + 0.5))
                    for aa in (a1, a2):
                        tip = ac + ra * np.array([math.cos(aa), math.sin(aa)])
                        e2 = P - tip
                        d2 = np.hypot(e2[:, 0], e2[:, 1]) + 1e-6
                        hit = d2 < br + AW
                        if hit.any():
                            nn = e2[hit] / d2[hit, None]
                            vn = (V[hit] * nn).sum(1)
                            Vh = V[hit]
                            Vh[vn < 0] -= 2 * vn[vn < 0, None] * nn[vn < 0]
                            V[hit] = Vh
                            P[hit] = tip + nn * (br + AW + 0.5)
                if 1 < len(P):  # толкаются
                    D = P[None, :, :] - P[:, None, :]
                    dd = np.hypot(D[..., 0], D[..., 1])
                    i, j = np.nonzero(np.triu(dd < 2 * br, 1))
                    if len(i):
                        dij = dd[i, j] + 1e-6
                        nn = D[i, j] / dij[:, None]
                        push = (2 * br - dij)[:, None] * 0.5 * nn
                        np.add.at(P, i, -push)
                        np.add.at(P, j, push)
                        rel = ((V[j] - V[i]) * nn).sum(1)
                        m = rel < 0
                        imp = rel[m, None] * nn[m] * 0.9
                        np.add.at(V, i[m], imp)
                        np.add.at(V, j[m], -imp)
                sp = np.hypot(V[:, 0], V[:, 1]) + 1e-6
                V *= (np.clip(sp, 0, 1100) / sp)[:, None]
                if len(P) * br * br / (R * R) > st["full"]:
                    st["boom"] = t  # места нет — круг лопается
                    st["flash"] = 1.0
                    d = P - c
                    dist = np.hypot(d[:, 0], d[:, 1]) + 1
                    V = d / dist[:, None] * rng.uniform(500, 1400, len(P))[:, None]
                    V[:, 1] -= 300
                    for a in np.linspace(0, 2 * math.pi, 60, endpoint=False):
                        shards.add(cx + R * math.cos(a), cy + R * math.sin(a), 2, (240, 240, 240), rng,
                                   (150, 600), (3, 6), a)
            shards.step(dt, g)
            st["flash"] = max(0.0, st["flash"] - dt * 2.5)
            if st["boom"] is not None and t - st["boom"] > 1.4:
                P, V, F, CD = new_round()
        img = np.zeros((H, W, 3), np.uint8)
        if st["boom"] is None:
            cv2.circle(img, (int(cx), int(cy)), int(R), (245, 245, 245), 3, cv2.LINE_AA)
        for (x, y), ff in zip(P, F):
            blit(img, ball_sprite(br, st["cols"][ff % len(st["cols"])]), x, y)
        if st["boom"] is None:
            for ac, a1, a2, ra in geom():
                for col, th in (((120, 120, 122), int(AW * 2)), ((178, 178, 180), int(AW * 2) - 7)):
                    cv2.ellipse(img, (int(ac[0]), int(ac[1])), (int(ra), int(ra)), 0, math.degrees(a1),
                                math.degrees(a2), col, th, cv2.LINE_AA)
            cv2.circle(img, (int(cx), int(cy)), 16, (200, 200, 205), -1, cv2.LINE_AA)
            cv2.circle(img, (int(cx), int(cy)), 6, (110, 110, 115), -1, cv2.LINE_AA)
        shards.draw(img)
        flash(img, st["flash"])
        w.write(img)
    w.close()


# ---------------------------------------------------------------- шарик в фигуре

def hexagon(path, dur, W, H, seed):
    """Глянцевый шарик в крутящейся неоновой фигуре. Каждый удар — шарик больше. Упёрся во все стенки — БУМ."""
    rng = np.random.default_rng(seed)
    SUB = 4
    dt = 1.0 / (FPS * SUB)
    cx, cy = W / 2, H / 2
    R = min(W, H) / 2 - 30
    glow = Glow(W, H)
    shards = Shards()
    w = _Writer(path, W, H)
    st = {}

    def new_round():
        sides = int(rng.choice([3, 4, 5, 6, 7, 8]))
        st.update(sides=sides, spin=rng.uniform(0.4, 1.0) * rng.choice([-1, 1]), g=rng.uniform(950, 1300),
                  hue=rng.random(), col=PALETTE[int(rng.integers(len(PALETTE)))], br=16.0, bounces=0,
                  dead=None, flash=0.4, rot=0.0, trail=[])
        return np.array([cx, cy - R * 0.3]), np.array([rng.uniform(-300, 300), 0.0])

    pos, vel = new_round()
    t = 0.0
    for f in range(int(dur * FPS) + 2):
        for _ in range(SUB):
            t += dt
            shards.step(dt, 600)
            st["flash"] = max(0.0, st["flash"] - dt * 2.5)
            if st["dead"] is not None:
                if t - st["dead"] > 1.2:
                    pos, vel = new_round()
                continue
            sides, br = st["sides"], st["br"]
            st["rot"] += st["spin"] * dt
            vel[1] += st["g"] * dt
            pos = pos + vel * dt
            for k in range(sides):
                a0 = st["rot"] + 2 * math.pi * k / sides
                a1 = st["rot"] + 2 * math.pi * (k + 1) / sides
                p0 = np.array([cx + R * math.cos(a0), cy + R * math.sin(a0)])
                p1 = np.array([cx + R * math.cos(a1), cy + R * math.sin(a1)])
                e = p1 - p0
                n = np.array([e[1], -e[0]]) / np.hypot(*e)
                if (np.array([cx, cy]) - p0) @ n < 0:
                    n = -n
                dd = (pos - p0) @ n
                if dd < br:
                    vn = vel @ n
                    if vn < 0:
                        wall_v = st["spin"] * np.array([-(pos[1] - cy), pos[0] - cx])
                        vel = vel - 2 * vn * n + 0.15 * wall_v
                        sp = float(np.hypot(*vel))
                        vel *= min(max(sp, 650), 1300) / max(sp, 1e-6)
                        st["br"] = br = min(br + 5.0, R * math.cos(math.pi / sides))
                        st["bounces"] += 1
                    pos = pos + n * (br - dd + 0.5)
            if st["br"] >= R * math.cos(math.pi / sides) * 0.96:  # места нет — взрыв
                st["dead"] = t
                st["flash"] = 1.0
                shards.add(pos[0], pos[1], 160, st["col"], rng, (300, 1300), (4, 10))
                for k in range(sides):
                    a = st["rot"] + 2 * math.pi * (k + 0.5) / sides
                    shards.add(cx + R * math.cos(a), cy + R * math.sin(a), 20, _bgr(st["hue"], 0.6, 1.0), rng,
                               (150, 600), (4, 9), a)
        img = np.zeros((H, W, 3), np.uint8)
        glow.clear()
        if st["dead"] is None:
            sides = st["sides"]
            pts = np.array([[cx + R * math.cos(st["rot"] + 2 * math.pi * k / sides),
                             cy + R * math.sin(st["rot"] + 2 * math.pi * k / sides)] for k in range(sides)])
            for k in range(sides):
                p0, p1 = pts[k], pts[(k + 1) % sides]
                col = _bgr(st["hue"] + k / sides * 0.3, 0.55, 1.0)
                cv2.line(img, tuple(p0.astype(int)), tuple(p1.astype(int)), col, 5, cv2.LINE_AA)
                cv2.line(glow.layer, tuple((p0 / 4).astype(int)), tuple((p1 / 4).astype(int)), col, 2, cv2.LINE_AA)
            glow.apply(img, 1.0)
            st["trail"].append((pos.copy(), st["br"]))
            st["trail"] = st["trail"][-8:]
            for i, (p, r) in enumerate(st["trail"][:-1]):
                k = (i + 1) / len(st["trail"])
                cv2.circle(img, (int(p[0]), int(p[1])), max(2, int(r * k)), tuple(int(v * 0.35 * k) for v in st["col"]),
                           -1, cv2.LINE_AA)
            blit(img, ball_sprite(st["br"], st["col"]), pos[0], pos[1])
            if st["bounces"]:
                text(img, str(st["bounces"]), (pos[0], pos[1]), 0.6 + st["br"] / 70, (255, 255, 255),
                     2 + int(st["br"] / 50))
        shards.draw(img)
        flash(img, st["flash"])
        w.write(img)
    w.close()


# ---------------------------------------------------------------- стекло (как «Will the ball multiply»)

def _blobs(w, h, cols, centers, rad):
    """Мягкая разноцветная заливка: несколько больших размытых пятен (считается в четверть размера)."""
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    acc = np.zeros((h, w, 3), np.float32)
    wsum = np.zeros((h, w), np.float32) + 1e-3
    for col, (bx, by), r in zip(cols, centers, rad):
        k = np.exp(-((xx - bx) ** 2 + (yy - by) ** 2) / (2 * r * r))
        acc += k[..., None] * np.array(col, np.float32)
        wsum += k
    return (acc / wsum[..., None]).clip(0, 255).astype(np.uint8)


def glass(path, dur, W, H, seed):
    """Правая половина круга — переливающееся стекло, снизу неоновые полукольца, в стекле множители xN.
    Шарики падают сверху, крошат стекло; добрался до xN — шарик размножается, множитель растёт.
    Стекла не осталось — оно лопается, новый раунд."""
    rng = np.random.default_rng(seed)
    SUB = 3
    dt = 1.0 / (FPS * SUB)
    cx, cy = W / 2, H / 2
    R = min(W, H) / 2 - 22
    c = np.array([cx, cy])
    g = 900.0
    br = 14
    glow = Glow(W, H)
    shards = Shards()
    w = _Writer(path, W, H)
    rails = [R * k for k in (0.27, 0.40, 0.53, 0.66, 0.79)]
    RW = 5
    BG = (42, 12, 3)
    qW, qH = W // 4, H // 4
    st = {}

    def new_round(now):
        h0 = rng.random()
        mask = np.zeros((H, W), np.uint8)
        cv2.ellipse(mask, (int(cx), int(cy)), (int(R - 3), int(R - 3)), 0, -90, 90, 255, -1)
        for rr in rails:  # дорожки проходят сквозь стекло
            cv2.ellipse(mask, (int(cx), int(cy)), (int(rr), int(rr)), 0, 0, 90, 0, RW + 2)
        toks = []
        chans = [(rails[k] + rails[k + 1]) / 2 for k in range(len(rails) - 1)]
        angs = [80, 52, 38, 28]
        for k, (rr, a) in enumerate(zip(chans, angs)):
            a = math.radians(a + rng.uniform(-6, 6))
            toks.append({"p": c + rr * np.array([math.cos(a), math.sin(a)]), "n": 6 - k, "glow": 0.0,
                         "col": PALETTE[int(rng.integers(len(PALETTE)))]})
        rr = (rails[-1] + R) / 2
        toks.append({"p": c + np.array([10.0, rr]), "n": 2, "glow": 0.0, "col": PALETTE[1]})
        cols = [_bgr(h, 0.62, 0.78) for h in (0.78, 0.5, 0.36, 0.9, 0.62)]  # фиолетовый, бирюза, зелень, розовый, синий
        cols = [cols[i] for i in rng.permutation(len(cols))]
        st.update(h0=h0, mask=mask, total=int((mask > 0).sum()), toks=toks, boom=None, flash=0.5, t0=now,
                  bcols=cols, bc=[(rng.uniform(qW * 0.5, qW), rng.uniform(0, qH)) for _ in cols],
                  bv=[rng.uniform(-6, 6, 2) for _ in cols], spawn=0.0)

    new_round(0.0)
    P = np.zeros((0, 2))
    V = np.zeros((0, 2))
    COL = []
    CD = np.zeros((0, 5))
    t = 0.0
    ang12 = np.linspace(0, 2 * math.pi, 12, endpoint=False)
    ring = np.column_stack([np.cos(ang12), np.sin(ang12)])
    pastel = [_bgr(h, 0.5, 0.85) for h in np.linspace(0, 1, 12, endpoint=False)]

    def add(pos, vel, cols):
        nonlocal P, V, CD
        P = np.vstack([P, pos])
        V = np.vstack([V, vel])
        COL.extend(cols)
        CD = np.vstack([CD, np.full((len(pos), 5), 0.7)])

    for f in range(int(dur * FPS) + 2):
        for _ in range(SUB):
            t += dt
            st["spawn"] += dt
            if st["boom"] is None and (len(P) == 0 or (st["spawn"] > 3.0 and len(P) < 3)):
                st["spawn"] = 0
                add(np.array([[cx - 6, cy - R + 26]]), np.array([[rng.uniform(-320, -60), 120.0]]),
                    [pastel[int(rng.integers(12))]])
            if len(P):
                V[:, 1] += g * dt
                P += V * dt
                CD = np.maximum(CD - dt, 0)
                d = P - c
                dist = np.hypot(d[:, 0], d[:, 1]) + 1e-6
                n = d / dist[:, None]
                hit = dist + br > R
                if hit.any():
                    vn = (V * n).sum(1)
                    o = hit & (vn > 0)
                    V[o] -= 2 * vn[o, None] * n[o]
                    P[hit] = c + n[hit] * (R - br - 0.5)
                d = P - c
                dist = np.hypot(d[:, 0], d[:, 1]) + 1e-6
                n = d / dist[:, None]
                low = P[:, 1] > cy
                for rr in rails:
                    gp = dist - rr
                    hit = low & (np.abs(gp) < br + RW / 2)
                    if hit.any():
                        s = np.sign(gp[hit])
                        s[s == 0] = 1
                        nn = n[hit] * s[:, None]
                        vn = (V[hit] * nn).sum(1)
                        Vh = V[hit]
                        Vh[vn < 0] -= 2 * vn[vn < 0, None] * nn[vn < 0]
                        V[hit] = Vh
                        P[hit] = c + n[hit] * (rr + s * (br + RW / 2 + 0.5))[:, None]
                    for ex in (cx - rr, cx + rr):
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
                if st["boom"] is None:
                    pts = (P[:, None, :] + ring[None] * (br + 1)).astype(int)
                    pts[..., 0] = pts[..., 0].clip(0, W - 1)
                    pts[..., 1] = pts[..., 1].clip(0, H - 1)
                    touch = st["mask"][pts[..., 1], pts[..., 0]] > 0
                    for i in np.nonzero(touch.any(1))[0][:30]:
                        nn = -(ring[touch[i]].mean(0))
                        ln = math.hypot(*nn)
                        if ln < 1e-3:
                            continue
                        nn /= ln
                        vn = V[i] @ nn
                        if vn < 0:
                            V[i] -= 2 * vn * nn
                        cp = P[i] - nn * (br + 2)
                        k = int(rng.integers(5, 9))
                        rad = br * rng.uniform(0.9, 1.9, k)
                        an = np.sort(rng.uniform(0, 2 * math.pi, k))
                        poly = (cp + np.column_stack([np.cos(an) * rad, np.sin(an) * rad])).astype(np.int32)
                        cv2.fillPoly(st["mask"], [poly], 0)
                        col = st["bcols"][int(rng.integers(len(st["bcols"])))]
                        shards.add(cp[0], cp[1], 5, tuple(min(255, int(v * 1.5)) for v in col), rng, (60, 260),
                                   (3, 6), math.atan2(-nn[1], -nn[0]))
                        P[i] += nn * 1.5
                    for j, tk in enumerate(st["toks"]):
                        e = P - tk["p"]
                        de = np.hypot(e[:, 0], e[:, 1])
                        near = np.nonzero((de < br + 27) & (CD[:, j] <= 0))[0]
                        if not len(near):
                            continue
                        i = near[0]
                        CD[i, j] = 0.8
                        m = min(tk["n"] - 1, max(0, 60 - len(P)))
                        if m > 0:
                            a = rng.uniform(0, 2 * math.pi, m)
                            sp = rng.uniform(350, 650, m)
                            add(tk["p"] + np.column_stack([np.cos(a), np.sin(a)]) * (24 + br + 2),
                                np.column_stack([np.cos(a) * sp, np.sin(a) * sp]), [pastel[int(q)] for q in rng.integers(0, 12, m)])
                            CD[-m:, j] = 0.8
                        tk["n"] += 1
                        tk["glow"] = 1.0
                sp = np.hypot(V[:, 0], V[:, 1]) + 1e-6
                V *= (np.clip(sp, 380, 1150) / sp)[:, None]
            shards.step(dt, g * 0.6)
            for tk in st["toks"]:
                tk["glow"] = max(0.0, tk["glow"] - dt * 2.5)
            st["flash"] = max(0.0, st["flash"] - dt * 2.5)
            if st["boom"] is None and f % 15 == 0:
                left = (st["mask"][::4, ::4] > 0).sum() * 16
                if left < st["total"] * 0.05 or t - st["t0"] > 75:
                    st["boom"] = t
                    st["flash"] = 1.0
                    ys, xs = np.nonzero(st["mask"][::14, ::14])
                    for x, y in zip(xs * 14, ys * 14):
                        shards.add(x, y, 1, tuple(min(255, int(v * 1.5)) for v in st["bcols"][0]), rng, (100, 600), (4, 8))
                    st["mask"][:] = 0
            if st["boom"] is not None and t - st["boom"] > 2.0:
                new_round(t)
                P, V, COL, CD = np.zeros((0, 2)), np.zeros((0, 2)), [], np.zeros((0, 5))
        # ---- кадр ----
        img = np.full((H, W, 3), BG, np.uint8)
        glow.clear()
        for k in range(len(st["bc"])):  # пятна на стекле плавно плывут
            st["bc"][k] = st["bc"][k] + st["bv"][k] / FPS
            bx, by = st["bc"][k]
            if not (qW * 0.45 < bx < qW * 1.05):
                st["bv"][k][0] *= -1
            if not (-10 < by < qH + 10):
                st["bv"][k][1] *= -1
        fill = cv2.resize(_blobs(qW, qH, st["bcols"], st["bc"], [qW * 0.22] * len(st["bc"])), (W, H))
        m = st["mask"] > 0
        img[m] = (img[m] * 0.15 + fill[m] * 0.85).astype(np.uint8)
        edge = cv2.morphologyEx(st["mask"], cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)) > 0
        img[edge] = (255, 205, 215)
        for k, rr in enumerate(rails):  # неоновые полукольца: тёмная обводка + светлая серединка
            h0 = st["h0"] + k * 0.11
            neon_arc(img, glow, c, rr, 0, 180, h0, h0 + 0.35, th=RW + 1, sat=0.6)
            neon_arc(img, None, c, rr, 0, 180, h0 + 0.05, h0 + 0.4, th=2, sat=0.25)
            for ex in (cx - rr, cx + rr):
                cv2.rectangle(img, (int(ex - 4), int(cy - 6)), (int(ex + 4), int(cy + 2)), BG, -1)
        neon_arc(img, glow, c, R, 0, 360, st["h0"], st["h0"] + 1.0, th=4, sat=0.55, segs=72)
        glow.apply(img, 0.6)
        tri = np.array([[cx - 13, cy - R - 2], [cx + 13, cy - R - 2], [cx, cy - R + 13]], np.int32)
        cv2.fillPoly(img, [tri], (230, 230, 80), cv2.LINE_AA)
        for tk in st["toks"]:
            p = (int(tk["p"][0]), int(tk["p"][1]))
            rr = int(27 * (1 + 0.2 * tk["glow"]))
            over = img.copy()
            cv2.circle(over, p, rr, tk["col"], -1, cv2.LINE_AA)
            cv2.addWeighted(over, 0.55, img, 0.45, 0, dst=img)
            cv2.circle(img, p, rr + 3, (90, 230, 250), 2, cv2.LINE_AA)
            cv2.circle(img, p, rr + 7, (60, 170, 200), 1, cv2.LINE_AA)
            text(img, f"x{tk['n']}", p, 0.6 if tk["n"] < 10 else 0.52, (70, 60, 60), 2, shadow=False)
        shards.draw(img)
        for (x, y), col in zip(P, COL):
            cv2.circle(img, (int(x), int(y)), br, col, -1, cv2.LINE_AA)
        flash(img, st["flash"])
        w.write(img)
    w.close()


# ---------------------------------------------------------------- спираль (как в примере с кристаллом)

def _octa(img, cx, cy, r, t):
    """Крутящийся полупрозрачный кристалл-октаэдр."""
    v = np.array([[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]], float)
    a, b = t * 1.3, t * 0.9
    Ry = np.array([[math.cos(a), 0, math.sin(a)], [0, 1, 0], [-math.sin(a), 0, math.cos(a)]])
    Rx = np.array([[1, 0, 0], [0, math.cos(b), -math.sin(b)], [0, math.sin(b), math.cos(b)]])
    p = v @ Ry.T @ Rx.T
    faces = [(0, 2, 4), (0, 4, 3), (0, 3, 5), (0, 5, 2), (1, 4, 2), (1, 3, 4), (1, 5, 3), (1, 2, 5)]
    cols = [(60, 220, 240), (80, 220, 120), (230, 200, 60), (200, 120, 240), (60, 200, 255), (120, 230, 80),
            (240, 160, 60), (220, 100, 220)]
    order = sorted(range(8), key=lambda i: p[list(faces[i]), 2].mean())
    for i in order:
        pts = np.array([[cx + p[j, 0] * r, cy + p[j, 1] * r] for j in faces[i]], np.int32)
        over = img.copy()
        cv2.fillPoly(over, [pts], cols[i], cv2.LINE_AA)
        cv2.addWeighted(over, 0.45, img, 0.55, 0, dst=img)
        cv2.polylines(img, [pts], True, (255, 255, 255), 1, cv2.LINE_AA)


def spiral(path, dur, W, H, seed):
    """Спираль, доверху набитая сотами. Белые шары залетают в неё снаружи и выедают соты витками —
    крошки сыплются вниз. Пусто — новый раунд."""
    rng = np.random.default_rng(seed)
    SUB = 3
    dt = 1.0 / (FPS * SUB)
    cx, cy = W / 2, H / 2
    R = min(W, H) / 2 - 24
    c = np.array([cx, cy])
    br = 19.0
    shards = Shards()
    w = _Writer(path, W, H)
    WALL = (218, 184, 30)
    st = {}

    def new_round(now):
        turns = rng.uniform(3.9, 4.6)
        a0 = R * 0.11
        tmax = 2 * math.pi * turns
        b = (R * 0.86 - a0) / tmax
        end = rng.uniform(0, 2 * math.pi)  # где открытый конец
        cr = 8.5
        step = cr * 1.95
        pts = []
        for j, y in enumerate(np.arange(cy - R, cy + R, step * 0.87)):
            off = step / 2 if j % 2 else 0
            for x in np.arange(cx - R, cx + R, step) + off:
                pts.append((x + rng.uniform(-1, 1), y + rng.uniform(-1, 1)))
        pts = np.array(pts)
        d = pts - c
        rho = np.hypot(d[:, 0], d[:, 1])
        phi = np.mod(np.arctan2(d[:, 1], d[:, 0]) - (end - tmax), 2 * math.pi)
        kf = np.floor((rho - a0 - b * phi) / (2 * math.pi * b))
        arm_in = a0 + b * (phi + 2 * math.pi * kf)
        Rc = a0 + b * tmax + 2 * math.pi * b * 0.9  # соты заполняют весь круг, и за последним витком тоже
        th_in = phi + 2 * math.pi * kf
        th_out = th_in + 2 * math.pi
        near_in = (kf >= 0) & (th_in <= tmax) & (rho - arm_in < cr + 3)
        arm_out = a0 + b * th_out
        near_out = (th_out <= tmax) & (arm_out - rho < cr + 3)
        ok = (rho < Rc) & (rho > a0 + 30) & ~near_in & ~near_out
        cells = pts[ok]
        layer = np.zeros((H, W, 3), np.uint8)
        polys = []
        for (x, y) in cells:
            a = math.atan2(y - cy, x - cx) + rng.uniform(-0.15, 0.15)
            rr = cr * rng.uniform(0.92, 1.05)
            poly = np.array([[x + rr * math.cos(a + k * math.pi / 3), y + rr * math.sin(a + k * math.pi / 3)]
                             for k in range(6)], np.int32)
            polys.append(poly)
        for poly in polys:
            cv2.fillPoly(layer, [poly], (99, 74, 44), cv2.LINE_AA)
            cv2.polylines(layer, [poly], True, (175, 140, 95), 1, cv2.LINE_AA)
        th = np.linspace(0, tmax, 1600)
        ang = th + (end - tmax)
        sp = np.column_stack([cx + (a0 + b * th) * np.cos(ang), cy + (a0 + b * th) * np.sin(ang)]).astype(np.int32)
        st.update(a0=a0, b=b, tmax=tmax, off=end - tmax, cells=cells, polys=polys, alive=np.ones(len(cells), bool),
                  total=len(cells), layer=layer, sp=sp, boom=None, flash=0.4, t0=now, last_change=now,
                  last_n=len(cells), RB=Rc + 2 * br + 60, add=0.0)
        n = int(rng.integers(2, 4))
        an = rng.uniform(0, 2 * math.pi, n)
        Pn = c + np.column_stack([np.cos(an), np.sin(an)]) * (st["RB"] - br - 8)
        Vn = np.column_stack([-np.sin(an), np.cos(an)]) * 650 * rng.choice([-1, 1])
        return Pn, Vn

    P, V = new_round(0.0)
    t = 0.0
    for f in range(int(dur * FPS) + 2):
        for _ in range(SUB):
            t += dt
            st["add"] += dt
            if st["boom"] is None and st["add"] > 7 and len(P) < 6:
                st["add"] = 0
                an = rng.uniform(0, 2 * math.pi)
                P = np.vstack([P, c + np.array([math.cos(an), math.sin(an)]) * (st["RB"] - br - 8)])
                V = np.vstack([V, np.array([-math.sin(an), math.cos(an)]) * 650])
            V[:, 1] += 450 * dt  # шары тяжёлые: падают на соты сверху и отскакивают
            P += V * dt
            d = P - c
            rho = np.hypot(d[:, 0], d[:, 1]) + 1e-6
            n = d / rho[:, None]
            out = rho + br > st["RB"]
            if out.any():
                vn = (V[out] * n[out]).sum(1)
                Vo = V[out]
                Vo[vn > 0] -= 2 * vn[vn > 0, None] * n[out][vn > 0]
                V[out] = Vo
                P[out] = c + n[out] * (st["RB"] - br - 0.5)
            a0, b, tmax = st["a0"], st["b"], st["tmax"]
            phi = np.mod(np.arctan2(d[:, 1], d[:, 0]) - st["off"], 2 * math.pi)
            for dk in (-1, 0, 1):
                kk = np.round((rho - a0 - b * phi) / (2 * math.pi * b)) + dk
                th = phi + 2 * math.pi * kk
                arm = a0 + b * th
                valid = (th >= 0) & (th <= tmax)
                gp = rho - arm
                hit = valid & (np.abs(gp) < br + 3)
                if hit.any():
                    s = np.sign(gp[hit])
                    s[s == 0] = 1
                    nn = n[hit] * s[:, None]
                    vn = (V[hit] * nn).sum(1)
                    Vh = V[hit]
                    Vh[vn < 0] -= 2 * vn[vn < 0, None] * nn[vn < 0]
                    V[hit] = Vh
                    P[hit] = c + n[hit] * (arm[hit] + s * (br + 3.5))[:, None]
            inn = rho < a0 + br + 4
            if inn.any():
                vn = (V[inn] * n[inn]).sum(1)
                Vi = V[inn]
                Vi[vn < 0] -= 2 * vn[vn < 0, None] * n[inn][vn < 0]
                V[inn] = Vi
                P[inn] = c + n[inn] * (a0 + br + 4.5)
            sp = np.hypot(V[:, 0], V[:, 1]) + 1e-6
            V *= (np.clip(sp, 600, 1000) / sp)[:, None]
            if st["boom"] is None:
                al = np.nonzero(st["alive"])[0]
                if len(al):
                    cc = st["cells"][al]
                    for bi in range(len(P)):
                        p = P[bi]
                        e = cc - p
                        hitc = np.hypot(e[:, 0], e[:, 1]) < br + 9
                        if hitc.any():
                            ids = al[hitc]
                            nn = p - st["cells"][ids].mean(0)  # соты твёрдые: шар отскакивает
                            ln = float(np.hypot(*nn))
                            if ln > 1e-3:
                                nn /= ln
                                vn = V[bi] @ nn
                                if vn < 0:
                                    V[bi] -= 2 * vn * nn
                            st["alive"][ids] = False
                            for q in ids:
                                cv2.fillPoly(st["layer"], [st["polys"][q]], (0, 0, 0), cv2.LINE_AA)
                                cv2.polylines(st["layer"], [st["polys"][q]], True, (0, 0, 0), 2, cv2.LINE_AA)
                                x, y = st["cells"][q]
                                shards.add(x, y, 2, (200, 165, 110), rng, (30, 160), (2.5, 5))
                alive_n = int(st["alive"].sum())
                if alive_n != st["last_n"]:
                    st["last_n"], st["last_change"] = alive_n, t
                if alive_n < st["total"] * 0.1 or t - st["last_change"] > 9 or t - st["t0"] > 70:
                    st["boom"] = t
                    st["flash"] = 1.0
                    for q in np.nonzero(st["alive"])[0][::3]:
                        x, y = st["cells"][q]
                        shards.add(x, y, 1, (200, 165, 110), rng, (100, 500), (3, 6))
                    st["alive"][:] = False
                    st["layer"][:] = 0
            shards.step(dt, 520)
            st["flash"] = max(0.0, st["flash"] - dt * 2.5)
            if st["boom"] is not None and t - st["boom"] > 1.6:
                P, V = new_round(t)
        img = st["layer"].copy()
        cv2.polylines(img, [st["sp"]], False, WALL, 6, cv2.LINE_AA)
        _octa(img, cx, cy, st["a0"] * 0.85, t)
        shards.draw(img)
        spr = ball_sprite(br, (250, 250, 250))
        for x, y in P:
            blit(img, spr, x, y)
        flash(img, st["flash"])
        w.write(img)
    w.close()
