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

    def reset():
        return np.array([cx, cy - R * 0.3]), np.array([rng.uniform(-300, 300), 0.0]), 16.0, rng.random(), []

    pos, vel, br, h0, trail = reset()
    rot = 0.0
    bounces = 0
    for f in range(int(dur * FPS) + 2):
        for _ in range(SUB):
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
                        br = min(br + 1.6, 120)
                        bounces += 1
                    pos = pos + n * (br - d + 0.5)
        if br >= 120:
            pos, vel, br, h0, trail = reset()
        img = np.zeros((H, W, 3), np.uint8)
        img[:] = (14, 9, 9)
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
        w.write(img)
    w.close()


def plinko(path, dur, W, H, seed):
    """Плинко: цветные шарики падают сквозь штырьки и копятся в лунках внизу."""
    rng = np.random.default_rng(seed)
    rows = 11
    gap = W / 13
    pegs = []
    for r in range(rows):
        y = 110 + r * (H - 300) / rows
        n = 12 if r % 2 == 0 else 11
        x0 = (W - (n - 1) * gap) / 2
        for c in range(n):
            pegs.append((x0 + c * gap, y))
    pegs = np.array(pegs)
    peg_r, br = 7.0, 11.0
    g = 900.0
    bins_y = H - 170
    nb = 12
    counts = np.zeros(nb)
    balls = []  # [x, y, vx, vy, hue]
    w = _Writer(path, W, H)
    dt = 1.0 / (FPS * SUB)
    h_base = rng.random()
    spawn_every = int(rng.integers(4, 8))
    base = np.zeros((H, W, 3), np.uint8)
    base[:] = (12, 8, 8)
    for x, y in pegs:
        cv2.circle(base, (int(x), int(y)), int(peg_r), (230, 225, 235), -1, cv2.LINE_AA)
    for k in range(nb + 1):
        x = k * W / nb
        cv2.line(base, (int(x), bins_y), (int(x), H - 10), (90, 80, 100), 3, cv2.LINE_AA)
    for f in range(int(dur * FPS) + 2):
        if f % spawn_every == 0 and len(balls) < 90:
            balls.append([W / 2 + rng.uniform(-8, 8), 30.0, rng.uniform(-30, 30), 0.0, h_base + rng.uniform(0, 0.35)])
        for _ in range(SUB):
            for b in balls:
                b[3] += g * dt
                b[0] += b[2] * dt
                b[1] += b[3] * dt
                if b[1] < bins_y:
                    d = pegs - (b[0], b[1])
                    dist = np.hypot(d[:, 0], d[:, 1])
                    i = int(np.argmin(dist))
                    if dist[i] < peg_r + br:
                        nx, ny = -d[i] / max(dist[i], 1e-6)
                        vn = b[2] * nx + b[3] * ny
                        if vn < 0:
                            b[2] -= 1.6 * vn * nx
                            b[3] -= 1.6 * vn * ny
                            b[2] += rng.uniform(-25, 25)
                        b[0] = pegs[i][0] + nx * (peg_r + br + 0.3)
                        b[1] = pegs[i][1] + ny * (peg_r + br + 0.3)
                if b[0] < br:
                    b[0], b[2] = br, abs(b[2]) * 0.6
                if b[0] > W - br:
                    b[0], b[2] = W - br, -abs(b[2]) * 0.6
        keep = []
        for b in balls:
            k = min(nb - 1, max(0, int(b[0] / (W / nb))))
            floor = H - 18 - counts[k] * 6.0
            if b[1] >= floor:
                counts[k] += 1
            else:
                keep.append(b)
        balls = keep
        if counts.max() * 6.0 > H - bins_y - 30:
            counts[:] = 0
            h_base = rng.random()
        img = base.copy()
        for k in range(nb):
            if counts[k]:
                x0 = int(k * W / nb) + 5
                x1 = int((k + 1) * W / nb) - 5
                hh = int(counts[k] * 6.0)
                cv2.rectangle(img, (x0, H - 12 - hh), (x1, H - 12), _bgr(h_base + k / nb * 0.4, 0.7, 0.95), -1)
        for b in balls:
            cv2.circle(img, (int(b[0]), int(b[1])), int(br), _bgr(b[4]), -1, cv2.LINE_AA)
        w.write(img)
    w.close()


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


GENERATORS = {"rings": rings, "strings": strings, "multiply": multiply, "hexagon": hexagon, "plinko": plinko,
              "painter": painter, "race": race}


def make(path, dur, W, H, seed, kind=None, allowed=None):
    rng = np.random.default_rng(seed)
    if kind is None:
        pool = [k for k in (allowed or GENERATORS) if k in GENERATORS] or list(GENERATORS)
        weights = [2 if k == "rings" else 1 for k in pool]
        kind = rng.choice(pool, p=np.array(weights) / sum(weights))
    GENERATORS[kind](path, dur, W, H, int(seed))
    return str(kind)
