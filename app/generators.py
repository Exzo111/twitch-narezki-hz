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
    def __init__(self):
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
            cv2.circle(img, (int(x), int(y)), 3, c, -1, cv2.LINE_AA)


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
        n = int(rng.integers(8, 17))
        minR = 64
        step = (maxR - minR) / (n - 1)
        h0 = rng.random()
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


def multiply(path, dur, W, H, seed):
    """Шарики в круге: каждый удар о стенку рождает новый шарик, пока круг не заполнится."""
    rng = np.random.default_rng(seed)
    cx, cy = W / 2, H / 2
    R = min(W, H) / 2 - 30
    g = 700.0
    br = 11
    w = _Writer(path, W, H)
    dt = 1.0 / (FPS * SUB)
    limit = int(rng.integers(120, 220))

    def reset():
        return [[cx, cy - 100, rng.uniform(-300, 300), 0.0, rng.random()]]

    balls = reset()
    hue_spin = rng.uniform(0.003, 0.01)
    for f in range(int(dur * FPS) + 2):
        for _ in range(SUB):
            born = []
            for b in balls:
                b[3] += g * dt
                b[0] += b[2] * dt
                b[1] += b[3] * dt
                dx, dy = b[0] - cx, b[1] - cy
                dist = math.hypot(dx, dy)
                if dist + br > R:
                    nx, ny = dx / dist, dy / dist
                    vn = b[2] * nx + b[3] * ny
                    if vn > 0:
                        b[2] -= 2 * vn * nx
                        b[3] -= 2 * vn * ny
                        sp = math.hypot(b[2], b[3])
                        k = min(max(sp, 500), 1000) / max(sp, 1e-6)
                        b[2] *= k
                        b[3] *= k
                    b[0] = cx + nx * (R - br - 0.5)
                    b[1] = cy + ny * (R - br - 0.5)
                    if vn > 0 and len(balls) + len(born) < limit and rng.random() < 0.45:
                        a = rng.uniform(-0.8, 0.8)
                        born.append([b[0], b[1], b[2] * math.cos(a) - b[3] * math.sin(a),
                                     b[2] * math.sin(a) + b[3] * math.cos(a), b[4] + rng.uniform(0.02, 0.08)])
            balls.extend(born)
        if len(balls) >= limit and f % (FPS * 3) == 0:
            balls = reset()
        img = np.zeros((H, W, 3), np.uint8)
        img[:] = (12, 8, 8)
        cv2.circle(img, (int(cx), int(cy)), int(R), (240, 240, 240), 4, cv2.LINE_AA)
        for b in balls:
            cv2.circle(img, (int(b[0]), int(b[1])), br, _bgr(b[4] + f * hue_spin), -1, cv2.LINE_AA)
        w.write(img)
    w.close()


GENERATORS = {"rings": rings, "strings": strings, "multiply": multiply}


def make(path, dur, W, H, seed, kind=None, allowed=None):
    rng = np.random.default_rng(seed)
    if kind is None:
        pool = [k for k in (allowed or GENERATORS) if k in GENERATORS] or list(GENERATORS)
        weights = [2 if k == "rings" else 1 for k in pool]
        kind = rng.choice(pool, p=np.array(weights) / sum(weights))
    GENERATORS[kind](path, dur, W, H, int(seed))
    return str(kind)
