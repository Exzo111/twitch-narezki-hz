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


def oval(c, x, y, a, b, ang, col):
    q = 1 << SH; p = (int((x * c.k + c.ox) * q), int((y * c.k + c.oy) * q)); deg = math.degrees(ang)
    cv2.ellipse(c.a, p, (int((a + 2) * c.k * q), int((b + 2) * c.k * q)), deg, 0, 360, (8, 6, 6), -1, cv2.LINE_AA, SH)
    cv2.ellipse(c.a, p, (int(a * c.k * q), int(b * c.k * q)), deg, 0, 360, col, -1, cv2.LINE_AA, SH)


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


def separate(p, v, r, hit):
    """Шарики расталкивают друг друга; hit — заодно обменяться скоростью."""
    n = len(p)
    if n < 2:
        return
    D = p[:, None] - p[None]; q = (D ** 2).sum(2); i, j = np.nonzero(np.triu(q < (2 * r) ** 2, 1))
    if not len(i):
        return
    d = np.sqrt(q[i, j]) + 1e-6; nn = D[i, j] / d[:, None]; push = nn * ((2 * r - d) * .45)[:, None]
    for k in (0, 1):
        p[:, k] += np.bincount(i, push[:, k], n) - np.bincount(j, push[:, k], n)
    if hit:
        rv = ((v[i] - v[j]) * nn).sum(1); imp = np.where(rv < 0, -rv * .97, 0)[:, None] * nn
        cnt = np.maximum(1, np.bincount(i, minlength=n) + np.bincount(j, minlength=n))
        for k in (0, 1):
            v[:, k] += (np.bincount(i, imp[:, k], n) - np.bincount(j, imp[:, k], n)) / cnt


class Tentacles:
    """Щупальца: растут из стенок круга и сжимаются; задетый шарик раздваивается. Нет места — взрыв."""
    fade = .84
    R, r, M, FULL = 450, 21., 16, 300

    def __init__(self, rnd):
        self.rnd = rnd; self.sp = Sparks(); self.hue = rnd.random(); self.start()

    def start(self):
        self.hue += .23; self.t = 0.0; self.boom = 0.0; self.shake = 0.0
        a = self.rnd.uniform(0, math.tau); self.p = np.array([[CX, CY]], float); self.v = np.array([[520 * math.cos(a), 520 * math.sin(a)]])
        self.h = np.array([self.rnd.random()]); self.cd = np.zeros(1); self.cr = np.zeros(1); self.cp = np.zeros((1, 3))
        self.limbs(); self.n = len(self.base); self.hot = np.zeros(self.n); self.mask = None; self.shape()

    def limbs(self):
        a = np.arange(12) * math.tau / 12; self.base = np.stack([np.cos(a) * self.R, np.sin(a) * self.R, a + math.pi], 1); self.ph = np.arange(12) % 2 * math.pi

    def bites(self, i):
        return True

    def split(self, i, a, s=520, n=9):
        """Шарик i превращается в два, разлетаются вокруг направления a."""
        hh = self.h[i] + self.rnd.uniform(.08, .3); self.cd[i] = .7; self.sp.burst(self.rnd, *self.p[i], hh, n, 330)
        o = np.array([-math.sin(a), math.cos(a)]) * 9; self.v[i] = (s * math.cos(a - .5), s * math.sin(a - .5))
        self.p = np.vstack([self.p, self.p[i] + o]); self.v = np.vstack([self.v, (s * math.cos(a + .5), s * math.sin(a + .5))])
        self.h = np.append(self.h, hh); self.cd = np.append(self.cd, .7); self.cr = np.append(self.cr, 0.0); self.cp = np.vstack([self.cp, (0, 0, 0)])

    def crush(self, dt):
        pass

    def shape(self):
        """Точки щупалец сейчас: [щупальце, точка, xy]."""
        s = .5 + .5 * np.sin(self.t * 2.3 + self.ph); self.sq = s ** 1.6
        L = 95 + 215 * self.sq * min(1, self.t / 1.5); u = np.linspace(0, 1, self.M)
        a = self.base[:, 2:3] + (.75 * np.sin(self.t * 1.9 + self.ph[:, None] + np.arange(12)[:, None] * 1.3 - u * 3.2) * u + .5 * (1 - self.sq[:, None]) * u ** 2)
        d = (L / (self.M - 1))[:, None]; x = np.cumsum(np.cos(a) * d, 1) - np.cos(a) * d; y = np.cumsum(np.sin(a) * d, 1) - np.sin(a) * d
        self.q = np.stack([CX + self.base[:, 0:1] + x, CY + self.base[:, 1:2] + y], 2); self.w = 30 - 21 * u ** .8

    def step(self, dt):
        self.sp.step(dt); self.t += dt; self.cd = np.maximum(0, self.cd - dt); self.hot = np.maximum(0, self.hot - 3 * dt)
        self.p += self.v * dt; self.v[:, 1] += (700 if self.boom else 260 * max(0, 1 - 1.3 * len(self.p) / self.FULL)) * dt
        if self.boom:
            self.boom -= dt
            if self.boom <= 0:
                self.start()
            return
        self.shape(); Q = self.q.reshape(-1, 2); W_ = np.tile(self.w, self.n)
        D = self.p[:, None] - Q[None]; d = np.hypot(D[..., 0], D[..., 1]) + 1e-6; o = W_ + self.r - d; j = o.argmax(1); n = len(self.p)
        for i in np.flatnonzero(o[np.arange(n), j] > 0):
            k = j[i]; nn = D[i, k] / d[i, k]; self.p[i] += nn * o[i, k]; vn = self.v[i] @ nn
            if vn < 0:
                self.v[i] -= 2 * vn * nn
            sp = math.hypot(*self.v[i]) or 1; self.v[i] *= min(760, max(430 if n < 220 else 0, sp)) / sp
            if self.cd[i] == 0 and self.bites(k // self.M) and len(self.p) < min(self.FULL, 3 * 2 ** (self.t / 1.9)):
                self.hot[k // self.M] = 1; self.split(i, math.atan2(nn[1], nn[0]))
        self.crush(dt)
        lim = self.R - 5 - self.r; held = self.cr > 0; keep = self.p[held].copy()
        for it in range(2 + len(self.p) // 60):
            separate(self.p, self.v, self.r, it == 0); c = self.p - (CX, CY)
            d = np.hypot(c[:, 0], c[:, 1]) + 1e-6; o = d > lim
            if o.any():
                nn = c[o] / d[o][:, None]; vn = (self.v[o] * nn).sum(1); self.v[o] -= np.where(vn > 0, 2 * vn, 0)[:, None] * nn; self.p[o] = (CX, CY) + nn * lim
        self.p[held] = keep  # зажатых соседи не выталкивают
        if len(self.p) >= self.FULL:
            self.shake += dt
            if self.shake > 1.2:
                c = self.p - (CX, CY); self.v = c * 3.3; self.v[:, 1] -= 220; self.boom = 1.7
                for _ in range(3):
                    self.sp.ring(self.rnd, self.R, self.rnd.random(), 130, 800)

    def limbs_draw(self, L, ox, oy):
        for i in range(12):
            hot = self.hot[i]; c = self.hue + i % 2 * .10
            for g, (k, sat, val) in enumerate(((1.18, .9, .28), (1, .82 - .5 * hot, .62 + .38 * hot))):  # тёмная обводка, потом тело
                for u in np.linspace(0, self.M - 1.001, 34):
                    a = int(u); f = u - a; x, y = self.q[i, a] * (1 - f) + self.q[i, a + 1] * f; w = self.w[a] * (1 - f) + self.w[a + 1] * f
                    disc(L, x + ox, y + oy, w * k, hsv(c + .10 * u / self.M, sat, val * (.75 + .25 * u / self.M)))
            for a in range(1, self.M - 1, 2):  # присоски
                T = self.q[i, a + 1] - self.q[i, a - 1]; T = T / (np.hypot(*T) + 1e-6); w = self.w[a]
                x, y = self.q[i, a] + (-T[1] * w * .38, T[0] * w * .38); disc(L, x + ox, y + oy, w * .30, hsv(c + .06, .35, .95))

    def draw(self, L, tr, t):
        ox, oy = (self.rnd.uniform(-9, 9) * self.shake * (not self.boom) for _ in "xy")
        if not self.boom:
            if self.mask is None:
                m = Canvas(np.zeros_like(L.a)); disc(m, CX, CY, self.R, (255, 255, 255))
                self.mask = m.a
            self.limbs_draw(L, ox, oy)
            cv2.bitwise_and(L.a, self.mask, L.a); c = hsv(self.hue + .05, .55, .9)
            arc(L, self.R, 0, math.tau, c, 9)
        for (x, y), h, cr, cp in zip(self.p, self.h, self.cr, self.cp):
            c = hsv(h, .78)
            if cr:  # сплющен
                oval(L, x + ox, y + oy, self.r * (1 + .35 * cr), self.r * (1 - .70 * cr), cp[2], c); continue
            disc(tr, x, y, self.r * .75, c)
            disc(L, x + ox, y + oy, self.r + 2, (8, 6, 6)); disc(L, x + ox, y + oy, self.r, c); disc(L, x + ox - self.r * .3, y + oy - self.r * .35, self.r * .25, hsv(h, .2))
        self.sp.draw(L)


STEEL = lambda v, hot=0.0: tuple(int(a * (1 - hot) + b * hot) for a, b in zip(hsv(.60, .13, v), hsv(.06, .75, min(1, v * 1.35))))  # noqa: E731


class Claws(Tentacles):
    """Стальные клешни: раскрываются у стенок и сжимаются; пойманные шарики плющит, и каждый лопается на два."""
    M = 12
    HOLD = (.72, .80, .92)  # поймать, сжать до конца, отпустить (доли цикла)

    def limbs(self):
        a = np.repeat(np.arange(8), 2) * math.tau / 8; self.base = np.stack([np.cos(a) * self.R, np.sin(a) * self.R, a + math.pi], 1)
        self.ph = np.repeat(np.arange(8) * 3 % 8 / 8, 2); self.side = np.tile([-1., 1.], 8); self.old = np.ones(8)

    def shape(self):
        p = (self.t / 1.75 + self.ph) % 1; self.p1 = p[::2]; h0, h1, _ = self.HOLD
        e = np.clip(p / .45, 0, 1); e = e * e * (3 - 2 * e); snap = np.clip((p - h0) / (h1 - h0), 0, 1) ** 2; op = .10 + .72 * e * (1 - snap) - .06 * snap
        u = np.linspace(0, 1, self.M); a = self.base[:, 2] + .22 * np.sin(self.t * 1.3 + self.ph * 9); arm = 62 + 48 * e * (1 - .3 * snap)
        self.pv = np.stack([CX + self.base[:, 0] + np.cos(a) * arm, CY + self.base[:, 1] + np.sin(a) * arm], 1); self.ang = a[::2]
        self.mouth = self.pv[::2] + np.stack([np.cos(self.ang), np.sin(self.ang)], 1) * 88
        d = 165 / (self.M - 1); g = a[:, None] + self.side[:, None] * (op[:, None] + .78 - 1.62 * u)
        x = np.cumsum(np.cos(g) * d, 1) - np.cos(g) * d; y = np.cumsum(np.sin(g) * d, 1) - np.sin(g) * d
        self.q = np.stack([self.pv[:, :1] + x, self.pv[:, 1:] + y], 2); self.w = 25 * (1 - u) ** .6 * (.72 + .5 * np.sin(u * math.pi)) + 4

    def bites(self, i):
        return False

    def crush(self, dt):
        h0, h1, h2 = self.HOLD; p = self.p1
        few = max(0.0, 1 - len(self.p) / 45)
        if few:  # пока шариков мало, их подтягивает к клешням, которые вот-вот сожмутся
            m = self.mouth[(p > .30) & (p < h0)]
            if len(m):
                D = m[None] - self.p[:, None]; j = np.hypot(D[..., 0], D[..., 1]).argmin(1); f = self.cr == 0
                self.v[f] += ((D[np.arange(len(j)), j] * 7 - self.v) * few * 5 * dt)[f]
        for c in range(8):
            if self.old[c] < h0 <= p[c]:  # щёлкнула: кто внутри — попался
                d = np.hypot(*(self.p - self.mouth[c]).T); d[self.cr > 0] = 1e9
                for i in np.argsort(d)[:7]:
                    if d[i] < 92:
                        self.cr[i] = 1e-3; self.cp[i] = (c, 0, 0)
            held = np.flatnonzero((self.cr > 0) & (self.cp[:, 0] == c))
            if h0 <= p[c] < h2:
                k = min(1, (p[c] - h0) / (h1 - h0)); self.hot[c * 2:c * 2 + 2] = k * (len(held) > 0)
                for n, i in enumerate(held):
                    z = self.mouth[c] + np.array([math.cos(self.ang[c]), math.sin(self.ang[c])]) * (n - (len(held) - 1) / 2) * min(24, 84 / len(held))
                    self.p[i] += (z - self.p[i]) * min(1, 22 * dt); self.v[i] = 0; self.cr[i] = max(1e-3, k); self.cp[i, 2] = self.ang[c]
            else:
                for i in held:
                    self.cr[i] = 0
                    if len(self.p) < self.FULL:
                        self.split(i, self.ang[c] + self.rnd.uniform(-.5, .5), 560, 16)
        self.old = p.copy()

    def limbs_draw(self, L, ox, oy):
        for i in range(0, self.n, 2):
            hot = max(self.hot[i], self.hot[i + 1]) * .75; dark, col, lite = STEEL(.16), STEEL(.52, hot), STEEL(.95, hot * .5)
            b = (CX + self.base[i, 0], CY + self.base[i, 1]); v = self.pv[i]; A = [(b[0] + ox, b[1] + oy), (v[0] + ox, v[1] + oy)]
            for k, cc in ((25, dark), (20, STEEL(.40, hot)), (6, STEEL(.78, hot))):
                line(L, A, cc, k * 2)
            for j in (i, i + 1):
                P = self.q[j]; T = np.gradient(P, axis=0); T /= np.hypot(T[:, 0], T[:, 1])[:, None] + 1e-6; N = np.stack([-T[:, 1], T[:, 0]], 1) * -self.side[j]
                for m in (3, 5, 7, 9):  # зубцы с внутренней стороны
                    e = P[m] + N[m] * (self.w[m] + 10); z = np.array([P[m] - T[m] * 10 + N[m] * self.w[m] * .5, e, P[m] + T[m] * 10 + N[m] * self.w[m] * .5])
                    cv2.fillPoly(L.a, [(((z + (ox, oy)) * L.k + (L.ox, L.oy)) * 16).astype(np.int32)], lite, cv2.LINE_AA, SH)
                for g, o, cc in ((3.5, 0, dark), (0, 0, col), (-.42, -.30, STEEL(.74, hot))):  # обводка, металл, светлая грань
                    for u in np.linspace(0, self.M - 1.001, 30):
                        a = int(u); f = u - a; w = self.w[a] * (1 - f) + self.w[a + 1] * f; x, y = P[a] * (1 - f) + P[a + 1] * f + N[a] * w * o
                        disc(L, x + ox, y + oy, w + g if g >= 0 else w * (1 + g), cc)
                line(L, P[1:-2] - N[1:-2] * (self.w[1:-2] * .55)[:, None] + (ox, oy), lite, 3)
            for q, cc in ((32, dark), (28, STEEL(.62, hot)), (17, dark), (14, STEEL(.85, hot))):  # болт
                disc(L, v[0] + ox, v[1] + oy, q, cc)


class Press(Claws):
    """Прессы: стальные плиты по очереди сходятся в центре; кто между ними — сплющен и лопается на два."""
    M, HW, CYC = 13, 150, 1.6

    def limbs(self):
        a = np.arange(6) * math.tau / 6 + math.pi / 6; self.base = np.stack([np.cos(a) * self.R, np.sin(a) * self.R, a + math.pi], 1); self.w = np.full(self.M, 15.)
        self.ph = np.zeros(6); self.old = 0.0; self.turn = 0

    def shape(self):
        p = self.t / self.CYC; self.turn = int(p) % 3; f = p % 1; self.f = f
        e = np.clip(f / .16, 0, 1) * .12 + .88 * np.clip((f - .34) / .22, 0, 1) ** 2; e = e if f < .72 else (1 - np.clip((f - .72) / .24, 0, 1) ** .7)
        a = self.base[:, 2]; ext = np.where(np.arange(6) % 3 == self.turn, 78 + (self.R - 78 - 24) * e, 78.); self.gap = 2 * (self.R - 78 - (self.R - 78 - 24) * e - 15)
        self.dir = np.stack([np.cos(a), np.sin(a)], 1); self.pv = np.array([CX, CY]) + self.base[:, :2] + self.dir * ext[:, None]
        z = np.linspace(-1, 1, self.M) * self.HW; nn = np.stack([-self.dir[:, 1], self.dir[:, 0]], 1); self.q = self.pv[:, None] + nn[:, None] * z[None, :, None]

    def crush(self, dt):
        ax = self.dir[self.turn]; la = np.array([-ax[1], ax[0]]); c = self.p - (CX, CY); u, v = c @ ax, c @ la
        few = max(0.0, 1 - len(self.p) / 60)
        if few and self.f < .5:  # пока шариков мало, их тянет под пресс
            f = self.cr == 0; self.v[f] += (((np.array([CX, CY]) - self.p) * 6 + self.v * .45 - self.v) * few * 5 * dt)[f]
        if .36 < self.f < .56 and self.gap < 330:
            for i in np.flatnonzero((self.cr == 0) & (np.abs(u) < self.gap / 2) & (np.abs(v) < self.HW - 24)):
                self.cr[i] = 1e-3
        held = np.flatnonzero(self.cr > 0)
        if self.f < .72 and len(held):
            k = max(1e-3, min(1, 1 - (self.gap - 18) / 60)); self.hot[[self.turn, self.turn + 3]] = k
            for i in held:
                self.p[i] -= ax * u[i] * min(1, max(0, 1 - self.gap / 330) * 30 * dt); self.v[i] = 0; self.cr[i] = k; self.cp[i, 2] = math.atan2(la[1], la[0])
        else:
            for i in held:
                self.cr[i] = 0
                if len(self.p) < self.FULL:
                    self.split(i, math.atan2(la[1], la[0]) + (0 if v[i] > 0 else math.pi) + self.rnd.uniform(-.9, .9), 600, 14)

    def limbs_draw(self, L, ox, oy):
        o = np.array([ox, oy])
        for i in np.argsort(np.arange(6) % 3 == self.turn):
            hot = self.hot[i] * .75; d = self.dir[i]; n = np.array([-d[1], d[0]]); v = self.pv[i] + o; b = np.array([CX, CY]) + self.base[i, :2] + o
            for w, cc in ((30, STEEL(.14)), (24, STEEL(.50)), (8, STEEL(.90))):  # шток
                line(L, [b, v - d * 20], cc, w)
            line(L, [b - d * 10, b + d * 44], STEEL(.14), 78); line(L, [b - d * 10, b + d * 40], STEEL(.36), 68)  # цилиндр
            H = self.HW
            for back, half, cc in ((34, H * .55, STEEL(.42, hot)), (14, H, STEEL(.58, hot)), (-6, H, STEEL(.80, hot))):  # плита слоями
                q = np.array([v - d * back - n * half, v - d * back + n * half, v - d * (back - 20) + n * half, v - d * (back - 20) - n * half])
                cv2.fillPoly(L.a, [((q * L.k + (L.ox, L.oy)) * 16).astype(np.int32)], cc, cv2.LINE_AA, SH); line(L, q, STEEL(.14), 3, True)
            for z in (-.8, -.4, .4, .8):
                disc(L, *(v - d * 4 + n * H * z), 5, STEEL(.18))


SCENES = {"claws": (Claws, "Клешни"), "press": (Press, "Прессы"), "tentacles": (Tentacles, "Щупальца"), "split": (Split, "Раздвоение"),
          "bubbles": (Bubbles, "Пузыри"), "grow": (Grow, "Рост"), "rings": (Rings, "Кольца"), "curves": (Curves, "Узоры")}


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
            k = .3 if fade >= 1 else .6 / (1 + len(getattr(sc, "p", getattr(sc, "r", 0) if name == "bubbles" else ())) / (25 if name == "bubbles" else 70))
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
