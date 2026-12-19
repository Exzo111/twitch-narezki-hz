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
