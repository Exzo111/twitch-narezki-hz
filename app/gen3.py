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
    g = 120.0  # в примере шарик почти парит
    glow = Glow(W, H)
    dust = Shards()
    w = _Writer(path, W, H)
    st = {}

    def new_level():
        style = rng.choice(["teal", "violet", "teal"])
        n = int(rng.integers(24, 31))
        minR = maxR * rng.uniform(0.32, 0.38)
        step = (maxR - minR) / (n - 1)
        base = rng.uniform(0, 360)
        shift = rng.uniform(7, 13) * rng.choice([-1, 1])
        spd = rng.uniform(25, 45) * rng.choice([-1, 1])
        gap = rng.uniform(85, 115) if style == "teal" else rng.uniform(20, 32)
        if style == "violet":
            shift = rng.uniform(15, 40) * rng.choice([-1, 1])
        st.update(style=style, rings=[{"r": minR + k * step, "rot": (base + k * shift) % 360, "alive": True}
                                      for k in range(n)],
                  spd=spd, gap=gap, th=max(3, int(step * 0.68)), br=6.0, flash=0.0)

    new_level()
    pos = c + rng.uniform(-20, 20, 2)
    vel = np.array([rng.uniform(-250, 250), -250.0])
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
                            if st["style"] != "teal":  # фиолетовые кольца рассыпаются пылью, бирюзовые просто исчезают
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
                            vel *= min(max(sp, 330), 520) / max(sp, 1e-6)
                        pos = c + n * (inner - br - 0.5)
            elif dist > maxR + 60:
                new_level()
                pos = c.copy()
                vel = np.array([rng.uniform(-250, 250), -250.0])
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
                nr = len(st["rings"])
                inner = 1 - k / max(1, nr - 1)  # внутренние кольца белее
                for i in range(n):
                    s0 = a0 + (a1 - a0) * i / n
                    s1 = a0 + (a1 - a0) * (i + 1) / n + 0.5
                    kk = min(1.0, max(0.0, i / n * 1.6 - inner * 0.9))
                    col = (int(255 - 90 * kk), int(255 - 85 * kk), int(255 - 185 * kk))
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
        if st["style"] == "teal":
            trail = trail[-1:]  # в бирюзовом примере у шарика нет хвоста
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
    g = 0.0  # в примере шарики летают без тяжести и забивают круг равномерно
    br = 11.0
    AW = 11.0
    shards = Shards()
    w = _Writer(path, W, H)
    st = {}

    def new_round():
        ra = R * rng.uniform(0.3, 0.36)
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
        a2 = rng.uniform(0, 2 * math.pi, n)
        V = np.column_stack([np.cos(a2), np.sin(a2)]) * 380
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
                    V[o] *= (np.clip(sp, 260, 520) / sp)[:, None]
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
                V *= (np.clip(sp, 200, 600) / sp)[:, None]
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
            cv2.circle(img, (int(cx), int(cy)), int(R), (245, 245, 245), 2, cv2.LINE_AA)
        for (x, y), ff in zip(P, F):
            blit(img, ball_sprite(br, st["cols"][ff % len(st["cols"])]), x, y)
        if st["boom"] is None:
            for ac, a1, a2, ra in geom():
                for col, th in (((105, 105, 108), int(AW * 2)), ((170, 170, 172), int(AW * 2) - 5)):
                    cv2.ellipse(img, (int(ac[0]), int(ac[1])), (int(ra), int(ra)), 0, math.degrees(a1),
                                math.degrees(a2), col, th, cv2.LINE_AA)
            gear = []  # шестерёнка на стыке дуг, как в примере
            for k in range(32):
                a = st["rot"] * 3 + k * math.pi / 16
                rr = 30 if k % 2 == 0 else 23
                gear.append((cx + rr * math.cos(a), cy + rr * math.sin(a)))
            cv2.fillPoly(img, [np.array(gear, np.int32)], (225, 225, 228), cv2.LINE_AA)
            cv2.circle(img, (int(cx), int(cy)), 9, (150, 150, 155), -1, cv2.LINE_AA)
            cv2.circle(img, (int(cx), int(cy)), 4, (90, 90, 95), -1, cv2.LINE_AA)
            for k in range(6):
                a = st["rot"] * 3 + k * math.pi / 3
                cv2.circle(img, (int(cx + 16 * math.cos(a)), int(cy + 16 * math.sin(a))), 3, (150, 150, 155), -1, cv2.LINE_AA)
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
    rails = [R * k for k in (0.30, 0.43, 0.56, 0.69, 0.82)]
    RW = 3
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
        pairs = [((212, 85, 47), (122, 179, 63)), ((143, 64, 208), (208, 63, 106)), ((200, 70, 60), (90, 60, 200)),
                 ((180, 150, 40), (210, 60, 150))]  # BGR: синий→зелёный, розовый→фиолетовый, …
        cols = [pairs[i] for i in rng.permutation(len(pairs))]
        st.update(h0=h0, mask=mask, total=int((mask > 0).sum()), toks=toks, boom=None, flash=0.5, t0=now,
                  pairs=cols, spawn=0.0, ang=rng.uniform(0, math.pi))
        st["bcols"] = [cols[0][0], cols[0][1]]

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
                        rad = br * rng.uniform(1.2, 2.8, k)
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
                        near = np.nonzero((de < br + 20) & (CD[:, j] <= 0))[0]
                        if not len(near):
                            continue
                        i = near[0]
                        CD[i, j] = 0.8
                        m = min(tk["n"] - 1, max(0, 8 - len(P)))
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
        # стекло: яркий двухцветный градиент, цвета медленно перетекают в следующую пару
        ph = (t / 14.0) % len(st["pairs"])
        i0p, kf = int(ph), ph - int(ph)
        pa, pb = st["pairs"][i0p], st["pairs"][(i0p + 1) % len(st["pairs"])]
        c1 = np.array(pa[0], float) * (1 - kf) + np.array(pb[0], float) * kf
        c2 = np.array(pa[1], float) * (1 - kf) + np.array(pb[1], float) * kf
        st["bcols"] = [tuple(int(v) for v in c1), tuple(int(v) for v in c2)]
        ga = st["ang"] + t * 0.05
        u = (np.cos(ga) * (np.arange(qW)[None, :] / qW) + np.sin(ga) * (np.arange(qH)[:, None] / qH))
        u = ((u - u.min()) / (u.max() - u.min() + 1e-6))[..., None].astype(np.float32)
        small = (c1[None, None, :] * (1 - u) + c2[None, None, :] * u).astype(np.uint8)
        fill = cv2.resize(small, (W, H))
        m = st["mask"] > 0
        img[m] = fill[m]
        edge = cv2.morphologyEx(st["mask"], cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)) > 0
        img[edge] = (250, 215, 225)
        for k, rr in enumerate(rails):  # тонкие радужные полукольца
            h0 = st["h0"] + k * 0.13
            neon_arc(img, None, c, rr, 0, 180, h0, h0 + 0.45, th=RW, sat=0.6)
            ex = cx + rr
            cv2.rectangle(img, (int(ex - 5), int(cy - 10)), (int(ex + 5), int(cy)), (60, 40, 30), -1)
            cv2.rectangle(img, (int(ex - 5), int(cy - 10)), (int(ex + 5), int(cy)), (200, 200, 220), 1)
        neon_arc(img, None, c, R, 0, 360, st["h0"], st["h0"] + 1.0, th=3, sat=0.55, segs=72)
        neon_arc(img, None, c, R * 1.08, -12, 105, st["h0"] + 0.5, st["h0"] + 0.9, th=3, sat=0.55)  # внешняя дуга справа
        tri = np.array([[cx - 13, cy - R - 2], [cx + 13, cy - R - 2], [cx, cy - R + 13]], np.int32)
        cv2.fillPoly(img, [tri], (230, 230, 80), cv2.LINE_AA)
        for tk in st["toks"]:
            p = (int(tk["p"][0]), int(tk["p"][1]))
            rr = int(20 * (1 + 0.2 * tk["glow"]))
            over = img.copy()
            cv2.circle(over, p, rr, tk["col"], -1, cv2.LINE_AA)
            cv2.addWeighted(over, 0.6, img, 0.4, 0, dst=img)
            cv2.circle(img, p, rr + 2, (110, 235, 250), 2, cv2.LINE_AA)
            cv2.circle(img, p, rr + 5, (60, 170, 210), 1, cv2.LINE_AA)
            text(img, f"x{tk['n']}", p, 0.5 if tk["n"] < 10 else 0.42, (80, 70, 70), 1, shadow=False)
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
    """Как в примере: спираль медленно крутится и, как шнек, тянет соты к центру. В центре кристалл —
    соты, доехавшие до него, разлетаются крошкой. Внешние витки пустеют первыми. Белые шары летают
    снаружи и тоже крошат соты, до которых достают. Всё съедено — новый раунд."""
    rng = np.random.default_rng(seed)
    SUB = 2
    dt = 1.0 / (FPS * SUB)
    cx, cy = W / 2, H / 2
    R = min(W, H) / 2 - 20
    c = np.array([cx, cy])
    br = 15.0
    shards = Shards()
    w = _Writer(path, W, H)
    WALL = (218, 184, 30)
    FILL, EDGE = (96, 66, 34), (168, 128, 78)
    RING = np.column_stack([np.cos(np.linspace(0, 2 * math.pi, 20, endpoint=False)),
                            np.sin(np.linspace(0, 2 * math.pi, 20, endpoint=False))])
    st = {}

    def new_round(now):
        turns = rng.uniform(5.0, 5.6)
        a0 = R * 0.1
        tmax = 2 * math.pi * turns
        b = (R * 0.93 - a0) / tmax
        rows = 6
        cells = []
        # соты в координатах коридора: th — где вдоль спирали, l — поперёк (0 — внутренняя стенка, 1 — внешняя)
        th = 0.9
        k = 0
        while th < tmax - 2 * math.pi - 0.05:
            r_mid = a0 + b * (th + math.pi)
            dth = (2 * math.pi * b / rows) / r_mid * 1.05
            for j in range(rows):
                l = (j + 0.5 + (0.5 if k % 2 else 0) * 0.0) / rows
                cells.append((th + (dth / 2 if j % 2 else 0), l))
            th += dth
            k += 1
        cells = np.array(cells)
        st.update(a0=a0, b=b, tmax=tmax, rot=rng.uniform(0, 2 * math.pi), spin=2 * math.pi / rng.uniform(10, 14),
                  th=cells[:, 0].copy(), l=cells[:, 1].copy(), total=len(cells), boom=None, flash=0.4, t0=now,
                  rows=rows, add=0.0, RB=a0 + b * tmax + 2 * br + 34)
        n = int(rng.integers(1, 3))
        an = rng.uniform(0, 2 * math.pi, n)
        Pn = c + np.column_stack([np.cos(an), np.sin(an)]) * (st["RB"] - br - 6)
        Vn = np.column_stack([-np.sin(an), np.cos(an)]) * 560
        return Pn, Vn

    def world(th, l):
        """Где сейчас сота: спираль повёрнута на rot, сота держит своё место в коридоре."""
        rr = st["a0"] + st["b"] * th + l * 2 * math.pi * st["b"]
        ang = th + st["rot"]
        return np.column_stack([cx + rr * np.cos(ang), cy + rr * np.sin(ang)]), rr, ang

    P, V = new_round(0.0)
    t = 0.0
    for f in range(int(dur * FPS) + 2):
        a0, b, tmax = st["a0"], st["b"], st["tmax"]
        thl = np.linspace(0, tmax, 1500)
        ang = thl + st["rot"]
        sp = np.column_stack([cx + (a0 + b * thl) * np.cos(ang), cy + (a0 + b * thl) * np.sin(ang)]).astype(np.int32)
        wall = np.zeros((H // 2, W // 2), np.uint8)  # стенки для шаров (в половинном размере — быстрее)
        cv2.polylines(wall, [sp // 2], False, 255, 4)
        for _ in range(SUB):
            t += dt
            st["add"] += dt
            if st["boom"] is None:
                dr = st["spin"] * dt
                st["rot"] += dr
                st["th"] -= dr  # шнек: сота стоит на месте, спираль крутится — сота едет к центру
                gone = st["th"] < 0.6
                if gone.any():
                    pos, _, _ = world(st["th"][gone], st["l"][gone])
                    for x, y in pos:
                        shards.add(x, y, 3, (205, 170, 115), rng, (80, 420), (2.5, 5))
                    keep = ~gone
                    st["th"], st["l"] = st["th"][keep], st["l"][keep]
            if st["add"] > 15 and len(P) < 3 and st["boom"] is None:
                st["add"] = 0
                an = rng.uniform(0, 2 * math.pi)
                P = np.vstack([P, c + np.array([math.cos(an), math.sin(an)]) * (st["RB"] - br - 6)])
                V = np.vstack([V, np.array([-math.sin(an), math.cos(an)]) * 560])
            P += V * dt
            pts = ((P[:, None, :] + RING[None] * (br + 1)) / 2).astype(int)
            pts[..., 0] = pts[..., 0].clip(0, W // 2 - 1)
            pts[..., 1] = pts[..., 1].clip(0, H // 2 - 1)
            touch = wall[pts[..., 1], pts[..., 0]] > 0
            for i in np.nonzero(touch.any(1))[0]:
                nn = -(RING[touch[i]].mean(0))
                ln = math.hypot(*nn)
                if ln < 1e-3:
                    continue
                nn /= ln
                vn = V[i] @ nn
                if vn < 0:
                    V[i] -= 2 * vn * nn
                P[i] += nn * 1.5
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
            inn = rho < a0 + br
            if inn.any():
                vn = (V[inn] * n[inn]).sum(1)
                Vi = V[inn]
                Vi[vn < 0] -= 2 * vn[vn < 0, None] * n[inn][vn < 0]
                V[inn] = Vi
            sp_ = np.hypot(V[:, 0], V[:, 1]) + 1e-6
            V *= (np.clip(sp_, 450, 650) / sp_)[:, None]
            if st["boom"] is None and len(st["th"]):  # шар крошит соты, которых касается
                pos, _, _ = world(st["th"], st["l"])
                hit = np.zeros(len(pos), bool)
                for p in P:
                    e = pos - p
                    hit |= np.hypot(e[:, 0], e[:, 1]) < br + 6
                if hit.any():
                    for x, y in pos[hit]:
                        shards.add(x, y, 2, (205, 170, 115), rng, (40, 200), (2.5, 5))
                    st["th"], st["l"] = st["th"][~hit], st["l"][~hit]
            if st["boom"] is None and (len(st["th"]) < 6 or t - st["t0"] > 85):
                st["boom"] = t
                st["flash"] = 0.8
                pos, _, _ = world(st["th"], st["l"])
                for x, y in pos:
                    shards.add(x, y, 1, (205, 170, 115), rng, (100, 400), (3, 6))
                st["th"] = st["th"][:0]
                st["l"] = st["l"][:0]
            shards.step(dt, 420)
            st["flash"] = max(0.0, st["flash"] - dt * 2.0)
            if st["boom"] is not None and t - st["boom"] > 1.6:
                P, V = new_round(t)
        # ---- кадр ----
        img = np.zeros((H, W, 3), np.uint8)
        if len(st["th"]):
            pos, rr, angs = world(st["th"], st["l"])
            hw = math.pi * b / st["rows"] * 0.86  # половина высоты соты поперёк коридора
            for (x, y), r_, a_ in zip(pos, rr, angs):
                hl = (2 * math.pi * b / st["rows"]) * 0.42  # половина длины вдоль коридора
                ca, sa = math.cos(a_), math.sin(a_)
                tx, ty = -sa, ca
                poly = np.array([[x + ca * hw * 0.55 + tx * hl, y + sa * hw * 0.55 + ty * hl],
                                 [x + ca * hw, y + sa * hw],
                                 [x + ca * hw * 0.55 - tx * hl, y + sa * hw * 0.55 - ty * hl],
                                 [x - ca * hw * 0.55 - tx * hl, y - sa * hw * 0.55 - ty * hl],
                                 [x - ca * hw, y - sa * hw],
                                 [x - ca * hw * 0.55 + tx * hl, y - sa * hw * 0.55 + ty * hl]], np.int32)
                cv2.fillPoly(img, [poly], FILL)
                cv2.polylines(img, [poly], True, EDGE, 1, cv2.LINE_AA)
        cv2.polylines(img, [sp], False, WALL, 4, cv2.LINE_AA)
        _octa(img, cx, cy, a0 * 0.85, t)
        shards.draw(img)
        spr = ball_sprite(br, (250, 250, 250))
        for x, y in P:
            blit(img, spr, x, y)
        flash(img, st["flash"])
        w.write(img)
    w.close()
