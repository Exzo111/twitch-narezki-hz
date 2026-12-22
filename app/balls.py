"""Фоны с шариками: сами считаем физику и рисуем (OpenCV), без сторонних программ."""
import colorsys
import glob
import math
import os
import random
import subprocess
import threading
import time

import cv2
import numpy as np

W, H, FPS, SUB = 1080, 960, 60, 4  # сцены считаются в поле 1080x960, рисуются под нужную высоту
CX, CY = W / 2, H / 2
SH = 4  # дробные пиксели OpenCV: 1/16


class Canvas:
    """Картинка нужного размера; координаты сцены (1080x960) переводятся в неё с сохранением пропорций."""
    def __init__(self, a):
        self.a = a
        h, w = a.shape[:2]
        self.k = min(w / W, h / H)
        self.ox, self.oy = w / 2 - CX * self.k, h / 2 - CY * self.k


def hsv(h, s=0.85, v=1.0):
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, s, v)
    return (int(b * 255), int(g * 255), int(r * 255))


def disc(c, x, y, r, col, th=-1):
    q = 1 << SH
    X, Y = (x * c.k + c.ox) * q, (y * c.k + c.oy) * q
    if abs(X) > 1e5 or abs(Y) > 1e5:  # улетел далеко за кадр
        return
    cv2.circle(c.a, (int(X), int(Y)), max(1, int(r * c.k * q)), col, th if th < 0 else max(1, round(th * c.k)), cv2.LINE_AA, SH)


def line(c, pts, col, th, closed=False):
    p = (np.asarray(pts, float) * c.k + (c.ox, c.oy)) * (1 << SH)
    cv2.polylines(c.a, [p.astype(np.int32)], closed, col, max(1, round(th * c.k)), cv2.LINE_AA, SH)


def arc(img, R, a0, a1, col, th):
    n = max(8, int((a1 - a0) * R / 7))
    t = np.linspace(a0, a1, n)
    line(img, np.stack([CX + R * np.cos(t), CY + R * np.sin(t)], 1), col, th)


class Sparks:
    """Осколки и искры."""
    def __init__(self):
        self.p = []

    def ring(self, rnd, R, hue, n=90, power=420):
        for _ in range(n):
            a = rnd.uniform(0, math.tau)
            v = rnd.uniform(0.25, 1) * power
            self.p.append([CX + R * math.cos(a), CY + R * math.sin(a), math.cos(a) * v, math.sin(a) * v - 80,
                           rnd.uniform(.5, 1.1), 0.0, rnd.uniform(2, 5.5), hue + rnd.uniform(-.06, .06)])

    def burst(self, rnd, x, y, hue, n=60, power=700):
        for _ in range(n):
            a = rnd.uniform(0, math.tau)
            v = rnd.uniform(0.1, 1) * power
            self.p.append([x, y, math.cos(a) * v, math.sin(a) * v - 100, rnd.uniform(.6, 1.4), 0.0,
                           rnd.uniform(3, 9), hue + rnd.uniform(-.1, .1)])

    def step(self, dt):
        for q in self.p:
            q[0] += q[2] * dt; q[1] += q[3] * dt; q[3] += 700 * dt; q[5] += dt
        self.p = [q for q in self.p if q[5] < q[4]]

    def draw(self, img):
        for q in self.p:
            k = 1 - q[5] / q[4]
            disc(img, q[0], q[1], q[6] * k + .5, hsv(q[7], .7, k))


class Rings:
    """Побег: шарик вылетает в проём, кольцо лопается, снаружи прирастают новые — бесконечно."""
    fade = 0.90

    def __init__(self, rnd):
        self.rnd = rnd; self.n = 8; self.hue = rnd.random(); self.made = 0
        self.rings = [self.new(118 + i * 45) for i in range(self.n)]
        self.x, self.y = CX, CY; a = rnd.uniform(0, math.tau)
        self.vx, self.vy = 420 * math.cos(a), 420 * math.sin(a); self.r = 17; self.sp = Sparks(); self.kick = 0

    def new(self, R):
        self.made += 1
        return {"R": R, "a": self.rnd.uniform(0, math.tau), "w": (1 if self.made % 2 else -1) * self.rnd.uniform(.7, 1.3),
                "h": self.hue + self.made * .045, "al": 0.0, "hit": 0.0}

    def step(self, dt):
        self.vy += 620 * dt; self.x += self.vx * dt; self.y += self.vy * dt
        for i, g in enumerate(self.rings):
            g["R"] += (118 + i * 45 - g["R"]) * min(1, 3.2 * dt); g["a"] += g["w"] * dt
            g["al"] = min(1, g["al"] + 2 * dt); g["hit"] = max(0, g["hit"] - 4 * dt)
        g = self.rings[0]; dx, dy = self.x - CX, self.y - CY; d = math.hypot(dx, dy) or 1e-6
        half = max(.34, 46 / g["R"])
        if d + self.r > g["R"] - 4:
            off = (math.atan2(dy, dx) - g["a"] + math.pi) % math.tau - math.pi
            if abs(off) < half - self.r * .55 / g["R"]:
                if d > g["R"] - 2:
                    self.sp.ring(self.rnd, g["R"], g["h"]); self.rings.pop(0)
                    self.rings.append(self.new(118 + self.n * 45)); self.kick = 1
            else:
                nx, ny = dx / d, dy / d; vn = self.vx * nx + self.vy * ny
                self.x, self.y = CX + nx * (g["R"] - 4 - self.r), CY + ny * (g["R"] - 4 - self.r)
                if vn > 0:
                    self.vx -= 2 * vn * nx; self.vy -= 2 * vn * ny
                    s = math.hypot(self.vx, self.vy); t = min(760, max(560, s))
                    j = self.rnd.uniform(-.22, .22); c, z = math.cos(j) * t / s, math.sin(j) * t / s
                    self.vx, self.vy = self.vx * c - self.vy * z, self.vx * z + self.vy * c; g["hit"] = 1
        self.kick = max(0, self.kick - 3 * dt); self.sp.step(dt)

    def draw(self, L, tr, t):
        c = hsv(t * .12 + .5, .75); disc(tr, self.x, self.y, self.r * .8, c)
        for i, g in enumerate(self.rings):
            half = max(.34, 46 / g["R"]); v = g["al"] * (1 - .06 * i)
            arc(L, g["R"], g["a"] + half, g["a"] + math.tau - half, hsv(g["h"], .8 - .6 * g["hit"], v), 7)
        self.sp.draw(L); disc(L, self.x, self.y, self.r, (255, 255, 255)); disc(L, self.x, self.y, self.r - 4, c)


class Grow:
    """Рост: с каждым ударом шарик больше, хвост остаётся, в конце взрыв и заново."""
    fade = 1.0
    R = 445

    def __init__(self, rnd):
        self.rnd = rnd; self.sp = Sparks(); self.start(); self.wipe = 0

    def start(self):
        a = self.rnd.uniform(-2.6, -.5); self.x, self.y, self.r = CX + self.rnd.uniform(-80, 80), CY - 150, 15.
        self.vx, self.vy = 520 * math.cos(a), 520 * math.sin(a); self.hue = self.rnd.random(); self.boom = 0; self.hit = 0

    def step(self, dt):
        self.sp.step(dt); self.hit = max(0, self.hit - 4 * dt)
        if self.boom:
            self.boom -= dt
            if self.boom <= 0:
                self.start()
            return
        self.vy += 900 * dt; self.x += self.vx * dt; self.y += self.vy * dt
        dx, dy = self.x - CX, self.y - CY; d = math.hypot(dx, dy) or 1e-6
        if d + self.r > self.R - 5:
            nx, ny = dx / d, dy / d; vn = self.vx * nx + self.vy * ny
            if vn > 0:
                self.vx -= 2 * vn * nx; self.vy -= 2 * vn * ny; self.r = self.r * 1.045 + 1.6; self.hit = 1
                s = math.hypot(self.vx, self.vy); t = min(1250, max(700, s * 1.01))
                self.vx *= t / s; self.vy *= t / s; self.sp.burst(self.rnd, CX + nx * self.R, CY + ny * self.R, self.hue, 8, 260)
            k = max(0, self.R - 5 - self.r); self.x, self.y = CX + nx * k, CY + ny * k
        if self.r > self.R * .86:
            for _ in range(7):
                a, q = self.rnd.uniform(0, math.tau), self.rnd.uniform(0, 300)
                self.sp.burst(self.rnd, CX + q * math.cos(a), CY + q * math.sin(a), self.rnd.random(), 75, 1150)
            self.boom = 1.5

    def draw(self, L, tr, t):
        if self.boom:
            cv2.convertScaleAbs(tr.a, tr.a, .86)
        else:
            c = hsv(self.hue + t * .16, .85); disc(tr, self.x, self.y, self.r + 2, (8, 6, 6)); disc(tr, self.x, self.y, self.r, c)
            disc(L, self.x, self.y, self.r + 2, (8, 6, 6)); disc(L, self.x, self.y, self.r, c)
            disc(L, self.x, self.y, self.r, (255, 255, 255), 4)
        arc(L, self.R, 0, math.tau, hsv(self.hue + t * .16, .15 + .6 * self.hit), 8); self.sp.draw(L)


class Split:
    """Раздвоение: шариков всё больше, пока не кончится место — круг лопается, и заново."""
    fade = 0.80
    R = 445

    def __init__(self, rnd):
        self.rnd = rnd; self.sp = Sparks(); self.start()

    def start(self):
        a = self.rnd.uniform(0, math.tau); self.p = np.array([[CX, CY - 120.]]); self.v = np.array([[600 * math.cos(a), 600 * math.sin(a)]])
        self.h = np.array([self.rnd.random()]); self.r = 23.; self.t = 0.; self.boom = 0.; self.full = 0.; self.shake = 0

    def step(self, dt):
        self.sp.step(dt); self.t += dt; self.v[:, 1] += (850 if self.boom else 850 * max(0, 1 - len(self.p) / 270)) * dt
        if self.boom:
            self.p += self.v * dt; self.boom -= dt
            if self.boom <= 0:
                self.start()
            return
        self.p += self.v * dt; lim = self.R - 5 - self.r; walls = None
        for it in range(3 + len(self.p) // 30):
            n = len(self.p)
            if n > 1:
                D = self.p[:, None] - self.p[None]; q = (D ** 2).sum(2); i, j = np.nonzero(np.triu(q < (2 * self.r) ** 2, 1))
                if len(i):
                    d = np.sqrt(q[i, j]) + 1e-6; nn = D[i, j] / d[:, None]; push = nn * ((2 * self.r - d) * .5 * .9)[:, None]
                    for k in (0, 1):
                        self.p[:, k] += np.bincount(i, push[:, k], n) - np.bincount(j, push[:, k], n)
                    if it == 0:
                        rv = ((self.v[i] - self.v[j]) * nn).sum(1); imp = np.where(rv < 0, -rv * .97, 0)[:, None] * nn
                        cnt = np.maximum(1, np.bincount(i, minlength=n) + np.bincount(j, minlength=n))
                        for k in (0, 1):
                            self.v[:, k] += (np.bincount(i, imp[:, k], n) - np.bincount(j, imp[:, k], n)) / cnt
            c = self.p - (CX, CY); d = np.hypot(c[:, 0], c[:, 1]) + 1e-6; o = d > lim
            if o.any():
                nn = c[o] / d[o][:, None]; self.p[o] = (CX, CY) + nn * lim
                if walls is None:
                    vn = (self.v[o] * nn).sum(1); vv = self.v[o] - np.where(vn > 0, 2 * vn, 0)[:, None] * nn
                    s = np.hypot(vv[:, 0], vv[:, 1]) + 1e-6; t = np.clip(s, 560 if len(self.p) < 120 else 0, 900); self.v[o] = vv * (t / s)[:, None]; walls = np.flatnonzero(o)
        want = int(2 ** (self.t / 2.0)); room = int(.90 * (self.R - 5) ** 2 / self.r ** 2)
        if walls is not None and len(self.p) < min(want, room):
            for i in walls[:min(want, room) - len(self.p)]:
                a = math.atan2(self.v[i, 1], self.v[i, 0]) + self.rnd.uniform(-.8, .8); s = 650
                self.p = np.vstack([self.p, self.p[i] + (self.rnd.uniform(-9, 9), self.rnd.uniform(-9, 9))])
                self.v = np.vstack([self.v, (s * math.cos(a), s * math.sin(a))]); self.h = np.append(self.h, self.h[i] + self.rnd.uniform(.05, .22))
        if len(self.p) >= room:
            self.full += dt; self.shake = self.full * 9
            if self.full > 1.1:
                c = self.p - (CX, CY); self.v = c * 3.2 + self.v * .5; self.v[:, 1] -= 260; self.boom = 1.9; self.shake = 0
                for k in range(3):
                    self.sp.ring(self.rnd, self.R, self.rnd.random(), 130, 800)

    def draw(self, L, tr, t):
        ox, oy = (self.rnd.uniform(-1, 1) * self.shake for _ in "xy")
        for (x, y), h in zip(self.p, self.h):
            c = hsv(h, .78); disc(tr, x, y, self.r * .75, c)
            disc(L, x + ox, y + oy, self.r, c); disc(L, x + ox - self.r * .3, y + oy - self.r * .35, self.r * .25, hsv(h, .25))
        if not self.boom:
            arc(L, self.R, 0, math.tau, hsv(t * .06, .25 + .7 * min(1, self.full)), 8)
        self.sp.draw(L)


class Ball:
    """Один шарик внутри круга."""
    def __init__(self, rnd, r=24, speed=560, y=CY - 120):
        a = rnd.uniform(0, math.tau)
        self.rnd, self.r, self.speed = rnd, r, speed
        self.x, self.y, self.vx, self.vy = CX + rnd.uniform(-60, 60), y, speed * math.cos(a), speed * math.sin(a)

    def step(self, dt, g=700):
        self.vy += g * dt; self.x += self.vx * dt; self.y += self.vy * dt

    def polar(self):
        return math.atan2(self.y - CY, self.x - CX), math.hypot(self.x - CX, self.y - CY)

    def bounce(self, R, jitter=.12):
        """Отскок от круга изнутри; возвращает угол удара или None."""
        a, d = self.polar()
        if d + self.r <= R:
            return None
        nx, ny = math.cos(a), math.sin(a); vn = self.vx * nx + self.vy * ny
        self.x, self.y = CX + nx * (R - self.r), CY + ny * (R - self.r)
        if vn <= 0:
            return None
        self.vx -= 2 * vn * nx; self.vy -= 2 * vn * ny
        s = math.hypot(self.vx, self.vy) or 1; t = min(self.speed * 1.7, max(self.speed, s)); j = self.rnd.uniform(-jitter, jitter)
        c, z = math.cos(j) * t / s, math.sin(j) * t / s
        self.vx, self.vy = self.vx * c - self.vy * z, self.vx * z + self.vy * c
        return a


class Bounce:
    """Отскок: один шарик с длинным радужным хвостом, от ударов идут волны."""
    fade = .965
    R = 445

    def __init__(self, rnd):
        self.rnd = rnd; self.b = Ball(rnd, 30, 640); self.sp = Sparks(); self.w = []; self.hue = rnd.random()

    def step(self, dt):
        self.b.step(dt); a = self.b.bounce(self.R - 5); self.sp.step(dt)
        if a is not None:
            self.w.append([a, 0.0]); self.sp.burst(self.rnd, CX + math.cos(a) * self.R, CY + math.sin(a) * self.R, self.hue, 22, 380)
        for q in self.w:
            q[1] += dt * 1.3
        self.w = [q for q in self.w if q[1] < 1]

    def draw(self, L, tr, t):
        self.hue += .12 / FPS; c = hsv(self.hue, .85); b = self.b
        disc(tr, b.x, b.y, b.r * .9, c); arc(L, self.R, 0, math.tau, hsv(self.hue + .5, .25), 8)
        for a, q in self.w:
            arc(L, self.R, a - q * math.pi, a + q * math.pi, hsv(self.hue, .5, (1 - q)), 16)
        self.sp.draw(L); disc(L, b.x, b.y, b.r, (255, 255, 255)); disc(L, b.x, b.y, b.r - 5, c)


class Escape:
    """Выход: проём крутится, шарики ищут выход; каждый раунд их на один больше."""
    fade = .90
    R = 430

    def __init__(self, rnd):
        self.rnd = rnd; self.sp = Sparks(); self.n = 0; self.a = rnd.uniform(0, math.tau); self.hue = rnd.random(); self.round()

    def round(self):
        self.n = self.n % 5 + 1; self.al = 0.0; self.end = 0.0; self.dir = self.rnd.choice((-1, 1)); self.hue += .17
        self.bs = [[Ball(self.rnd, 24, 620, CY), False, i / self.n + self.hue] for i in range(self.n)]

    def step(self, dt):
        self.a += .95 * self.dir * dt; self.al = min(1, self.al + 2.5 * dt); self.sp.step(dt); half = .30
        for q in self.bs:
            b = q[0]; b.step(dt, 500)
            if q[1]:
                continue
            a, d = b.polar()
            if d + b.r > self.R - 5:
                if abs((a - self.a + math.pi) % math.tau - math.pi) < half - b.r * .5 / self.R:
                    if d > self.R:
                        q[1] = True; self.sp.burst(self.rnd, b.x, b.y, q[2], 50, 520)
                else:
                    b.bounce(self.R - 5)
        if all(q[1] for q in self.bs):
            if not self.end:
                self.sp.ring(self.rnd, self.R, self.hue, 170, 620)
            self.end += dt
            if self.end > .9:
                self.round()

    def draw(self, L, tr, t):
        if not self.end:
            for i in range(24):
                w = (math.tau - .6) / 24; a = self.a + .30 + i * w
                arc(L, self.R, a, a + w * 1.02, hsv(self.hue + i / 60, .75, self.al), 11)
        for b, out, h in self.bs:
            disc(tr, b.x, b.y, b.r * .8, hsv(h)); disc(L, b.x, b.y, b.r, (255, 255, 255)); disc(L, b.x, b.y, b.r - 4, hsv(h))
        self.sp.draw(L)


class Keys:
    """Мелодия: круг из клавиш, каждая вспыхивает от удара и пускает волну."""
    fade = .93
    R = 432
    N = 28

    def __init__(self, rnd):
        self.rnd = rnd; self.k = [0.0] * self.N; self.w = []; self.sp = Sparks(); self.hue = rnd.random()
        self.bs = [Ball(rnd, 22, 600) for _ in range(3)]

    def step(self, dt):
        self.sp.step(dt); self.k = [max(0, v - 1.5 * dt) for v in self.k]
        for b in self.bs:
            b.step(dt, 520); a = b.bounce(self.R - 16)
            if a is not None:
                i = int(a % math.tau / math.tau * self.N) % self.N; self.k[i] = 1
                for o in (-1, 1):
                    self.k[(i + o) % self.N] = max(.45, self.k[(i + o) % self.N])
                x, y = CX + math.cos(a) * self.R, CY + math.sin(a) * self.R
                self.w.append([x, y, 0.0, i / self.N + self.hue]); self.sp.burst(self.rnd, x, y, i / self.N + self.hue, 14, 300)
        for q in self.w:
            q[2] += dt * 1.2
        self.w = [q for q in self.w if q[2] < 1]

    def draw(self, L, tr, t):
        for x, y, q, h in self.w:
            disc(L, x, y, 20 + 300 * q, hsv(h, .7, .55 * (1 - q) ** 1.5), 4)
        st = math.tau / self.N
        for i, v in enumerate(self.k):
            arc(L, self.R + 8 * v, i * st + .022, (i + 1) * st - .022, hsv(i / self.N + self.hue, .85 - .5 * v, .38 + .62 * v), 24)
        self.sp.draw(L)
        for b in self.bs:
            h = b.polar()[0] / math.tau + self.hue
            disc(tr, b.x, b.y, b.r * .8, hsv(h, .6)); disc(L, b.x, b.y, b.r, (255, 255, 255)); disc(L, b.x, b.y, b.r - 4, hsv(h, .75))


class Curves:
    """Узоры: светящиеся фигуры рисуют сами себя, крутятся и меняются, внутри летает шарик."""
    fade = .90
    R = 450
    ROSE = ((5, 1), (3, 1), (7, 2), (4, 1), (7, 3), (8, 3), (6, 1))
    LISS = ((3, 4), (5, 4), (2, 3), (5, 6), (3, 5))

    def __init__(self, rnd):
        self.rnd = rnd; self.b = Ball(rnd, 20, 600); self.hue = rnd.random(); self.i = rnd.randrange(99); self.t = 0.0; self.hit = 0.0

    def step(self, dt):
        self.b.step(dt, 450); self.t += dt; self.hit = max(0, self.hit - 3 * dt)
        if self.b.bounce(self.R - 5) is not None:
            self.hit = 1
        if self.t > 9:
            self.t = 0; self.i += 1; self.hue += .21

    def _path(self, L, x, y, rot, hue, th, lo, hi):
        c, s = math.cos(rot), math.sin(rot); p = np.stack([CX + x * c - y * s, CY + x * s + y * c], 1); n = len(p); m = 40
        for i in range(m):
            a, b = max(lo, i / m), min(hi, (i + 1) / m)
            if b > a:
                line(L, p[int(a * n):int(b * n) + 2], hsv(hue + i / m * .55, .8), th)

    def draw(self, L, tr, t):
        g = lambda v: max(0.0, min(1.0, v)) ** .8  # noqa: E731
        hi, lo = g(self.t / 3), g((self.t - 6.5) / 2.5); n, d = self.ROSE[self.i % len(self.ROSE)]; f, q = self.LISS[self.i % len(self.LISS)]
        u = np.linspace(0, math.tau * d, 1600); r = 395 * np.cos(n / d * u)
        self._path(L, r * np.cos(u), r * np.sin(u), t * .35, self.hue, 6, lo, hi)
        u = np.linspace(0, math.tau, 900); self._path(L, 200 * np.sin(f * u + t * .5), 200 * np.sin(q * u), -t * .6, self.hue + .45, 5, lo, hi)
        arc(L, self.R, 0, math.tau, hsv(self.hue, .5, .3 + .7 * self.hit), 6); b = self.b
        disc(tr, b.x, b.y, b.r * .85, hsv(self.hue + .8, .5)); disc(L, b.x, b.y, b.r, (255, 255, 255))


class Bubbles:
    """Пузыри: шарики летают и оставляют пузыри, те раздуваются до соседей и заполняют весь кадр, потом лопаются волной."""
    fade = .86
    bw, bh = W / 2, H / 2  # половины поля; render() подставляет размер всего кадра

    def __init__(self, rnd):
        self.rnd = rnd; self.np = np.random.default_rng(rnd.randrange(1 << 30)); self.sp = Sparks(); self.start()

    def start(self):
        self.c = np.zeros((0, 2)); self.r = np.zeros(0); self.age = np.zeros(0); self.pop = np.zeros(0); self.hue = self.rnd.random()
        self.t = 0.0; self.next = .4; self.full = 0.0; self.bs = [Ball(self.rnd, 20, 640, CY) for _ in range(3)]; self.wave = 0.0

    def free(self, q):
        """Радиус самого большого пузыря, который влезет в точках q."""
        f = np.minimum(self.bw - np.abs(q[:, 0] - CX), self.bh - np.abs(q[:, 1] - CY))
        if len(self.r):
            f = np.minimum(f, (np.hypot(q[:, None, 0] - self.c[None, :, 0], q[:, None, 1] - self.c[None, :, 1]) - self.r).min(1))
        return f

    def add(self, x, y, rad):
        self.c = np.vstack([self.c, (x, y)]); self.r = np.append(self.r, rad); self.age = np.append(self.age, 0.0); self.pop = np.append(self.pop, 0.0)

    def size(self):
        k = np.clip(self.age / .7, 0, 1); return self.r * np.maximum(0, 1 - (1 - k) ** 3 + .10 * np.sin(k * math.pi) * (k < 1) * (1 - k)) - 1.2

    def fly(self, b, dt):
        b.step(dt, 0)
        for ax, c, lim in (("x", CX, self.bw), ("y", CY, self.bh)):
            p, v = getattr(b, ax), getattr(b, "v" + ax)
            if abs(p - c) > lim - b.r:
                setattr(b, ax, c + math.copysign(lim - b.r, p - c)); setattr(b, "v" + ax, -math.copysign(abs(v), p - c))
        if len(self.r):
            dx, dy = b.x - self.c[:, 0], b.y - self.c[:, 1]; d = np.hypot(dx, dy) + 1e-6; o = self.size() + b.r - d; i = int(o.argmax())
            if o[i] > 0:
                nx, ny = dx[i] / d[i], dy[i] / d[i]; vn = b.vx * nx + b.vy * ny
                b.x += nx * o[i]; b.y += ny * o[i]
                if vn < 0:
                    b.vx -= 2 * vn * nx; b.vy -= 2 * vn * ny

    def step(self, dt):
        self.sp.step(dt); self.t += dt; self.age += dt
        if self.full:
            self.full += dt
            if self.full > 1.3:
                self.wave += 1150 * dt; d = np.hypot(self.c[:, 0] - CX, self.c[:, 1] - CY)
                for i in np.flatnonzero((self.pop == 0) & (d < self.wave)):
                    self.pop[i] = 1; self.sp.burst(self.rnd, *self.c[i], self.color(i), int(3 + self.r[i] / 7), 260 + 3 * self.r[i])
                if self.wave > math.hypot(self.bw, self.bh) + 700:
                    self.start()
            return
        for b in self.bs:
            self.fly(b, dt)
        if self.t < self.next:
            return
        self.next = self.t + max(.035, .30 * math.exp(-self.t / 5.5))
        if self.bs and len(self.r) < 60:  # пузырь остаётся там, где пролетел шарик
            b = self.bs[len(self.r) % len(self.bs)]; f = float(self.free(np.array([[b.x, b.y]]))[0])
            if f > 26:
                self.add(b.x, b.y, min(f, self.rnd.uniform(55, 120))); return
        q = np.stack([CX + self.np.uniform(-self.bw, self.bw, 900), CY + self.np.uniform(-self.bh, self.bh, 900)], 1); f = self.free(q); i = int(f.argmax())
        for _ in range(3):  # подвинуть в самое свободное место рядом
            z = q[i] + self.np.normal(0, max(2, f[i] * .35), (60, 2)); g = self.free(z); j = int(g.argmax())
            if g[j] > f[i]:
                q[i], f[i] = z[j], g[j]
        self.bs = [b for b in self.bs if f[i] > 34 or self.sp.burst(self.rnd, b.x, b.y, self.hue, 25, 300)]
        if f[i] < 8.5:
            self.full = dt
        else:
            self.add(*q[i], min(f[i], 120))

    def color(self, i):
        return self.hue + math.hypot(self.c[i, 0] - CX, self.c[i, 1] - CY) / 1100 + .05 * math.sin(i * 2.4)

    def draw(self, L, tr, t):
        z = self.size(); g = 1 + .035 * math.sin(self.full * 22) if self.full else 1
        for i in np.flatnonzero(self.pop == 0):
            x, y = self.c[i]; q = max(1.5, z[i]); h = self.color(i) + t * .05; new = max(0, 1 - self.age[i] / .5)
            disc(L, x, y, q, hsv(h, .82 - .5 * new, min(1, .92 * g))); disc(L, x, y, q * .80, hsv(h + .03, .72 - .4 * new, 1))
            disc(L, x - q * .36, y - q * .38, q * .17, hsv(h, .15))
        self.sp.draw(L)
        for b in self.bs:
            disc(tr, b.x, b.y, b.r * .8, (220, 220, 220)); disc(L, b.x, b.y, b.r, (255, 255, 255))


SCENES = {"split": (Split, "Раздвоение"), "grow": (Grow, "Рост"), "rings": (Rings, "Кольца"), "escape": (Escape, "Выход"),
          "bounce": (Bounce, "Отскок"), "keys": (Keys, "Мелодия"), "curves": (Curves, "Узоры"), "bubbles": (Bubbles, "Пузыри")}


def render(name, out, seconds, height=H, seed=None, start=0.0, width=W):
    """Рисует сцену в файл без звука. start — сколько секунд сцены пропустить."""
    from util import NO_WINDOW, check_cancel, ffmpeg_bin
    sc = SCENES[name][0](random.Random(seed))
    k = min(width / W, height / H); sc.bw, sc.bh = width / 2 / k, height / 2 / k
    fade = sc.fade; tr = Canvas(np.zeros((height, width, 3), np.uint8))
    yy, xx = np.mgrid[0:height, 0:width]
    q = np.clip(1 - np.hypot(xx - width / 2, yy - height / 2) / (800 * width / W), 0, 1)[..., None]
    bg = (q * (30, 17, 17) + (9, 7, 7)).astype(np.uint8); small = (width // 4, height // 4)
    p = subprocess.Popen([ffmpeg_bin(), "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{width}x{height}",
                          "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
                          "-movflags", "+faststart", "-f", "mp4", out], stdin=subprocess.PIPE, creationflags=NO_WINDOW)
    ok = False
    try:
        for f in range(-int(start * FPS), int(seconds * FPS)):
            if f % 30 == 0:
                check_cancel()
            for _ in range(SUB):
                sc.step(1 / FPS / SUB)
            if fade < 1:
                cv2.convertScaleAbs(tr.a, tr.a, fade); cv2.subtract(tr.a, (1, 1, 1, 0), tr.a)  # без серых следов
            L = Canvas(cv2.convertScaleAbs(tr.a, None, .55 if fade < 1 else .8)); sc.draw(L, tr, f / FPS + start)
            if f < 0:
                continue
            g = cv2.GaussianBlur(cv2.resize(L.a, small, interpolation=cv2.INTER_AREA), (0, 0), 7 * width / W)
            g = cv2.resize(g, (width, height), interpolation=cv2.INTER_LINEAR)
            k = .3 if fade >= 1 else .6 / (1 + len(getattr(sc, "p", getattr(sc, "r", 0) if name == "bubbles" else ())) / (70 if name == "split" else 25))
            p.stdin.write(cv2.add(cv2.add(bg, L.a), cv2.convertScaleAbs(g, None, k)).tobytes())
        p.stdin.close(); ok = p.wait() == 0
    finally:
        if not ok:
            p.kill(); p.wait()
            if os.path.exists(out):
                os.remove(out)
    if not ok:
        raise RuntimeError("не получилось записать видео с шариками")


# ---------- запас готовых видео: первые разы рисуем новые, потом берём случайный кусок ----------
POOL = 3
_LOCK = threading.Lock()  # по одному: рисование и так занимает процессор


def background(name, seconds, height):
    """Путь к видео со сценой нужной высоты и случайное начало."""
    from util import WORK, log
    d = os.path.join(WORK, "balls"); os.makedirs(d, exist_ok=True); height -= height % 2
    base = f"{name}_{height}_"
    length = 60 if seconds <= 58 else int(seconds) + 2
    with _LOCK:
        ready = [f for f in glob.glob(os.path.join(glob.escape(d), glob.escape(base) + "*.mp4")) if ".tmp" not in f]
        fit = [f for f in ready if int(os.path.basename(f)[len(base):].split("_")[0]) >= seconds]
        if len(fit) >= POOL:
            f = random.choice(fit); ln = int(os.path.basename(f)[len(base):].split("_")[0])
            return f, random.uniform(0, max(0.0, ln - seconds - .5))
        log(f"Рисую фон с шариками «{SCENES[name][1]}» ({len(fit) + 1} из {POOL}, потом беру готовые)…")
        out = os.path.join(d, f"{base}{length}_{int(time.time() * 1000)}.mp4"); tmp = out + ".tmp"
        render(name, tmp, length, height)
        os.replace(tmp, out)
        return out, 0.0
