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
    COUNT, R0, GAP, TH, HOLES = 8, 118, 45, 7, 1
    LAST = 9  # после скольких пробитых колец финал

    def __init__(self, rnd):
        self.rnd = rnd; self.sp = Sparks(); self.start()

    def start(self):
        rnd = self.rnd; self.n = self.COUNT; self.hue = rnd.random(); self.made = 0; self.broke = 0; self.end = 0.0
        self.rings = [self.new(self.R0 + i * self.GAP) for i in range(self.n)]
        self.x, self.y = CX, CY; a = rnd.uniform(0, math.tau)
        self.vx, self.vy = 420 * math.cos(a), 420 * math.sin(a); self.r = 17; self.kick = 0

    def new(self, R):
        self.made += 1
        return {"R": R, "a": self.rnd.uniform(0, math.tau), "w": (1 if self.made % 2 else -1) * self.rnd.uniform(.7, 1.3),
                "h": self.hue + self.made * .045, "al": 0.0, "hit": 0.0}

    def step(self, dt):
        self.vy += 620 * dt; self.x += self.vx * dt; self.y += self.vy * dt
        for i, g in enumerate(self.rings):
            g["R"] += (self.R0 + i * self.GAP - g["R"]) * min(1, 3.2 * dt); g["a"] += g["w"] * dt
            g["al"] = min(1, g["al"] + 2 * dt); g["hit"] = max(0, g["hit"] - 4 * dt)
        if self.end:
            self.sp.step(dt); self.end -= dt
            if self.end <= 0:
                self.start()
            return
        g = self.rings[0]; dx, dy = self.x - CX, self.y - CY; d = math.hypot(dx, dy) or 1e-6
        half = max(.34, 46 / g["R"])
        if d + self.r > g["R"] - 4:
            q = math.tau / self.HOLES; off = (math.atan2(dy, dx) - g["a"] + q / 2) % q - q / 2
            if abs(off) < half - self.r * .55 / g["R"]:
                if d > g["R"] - 2:
                    self.sp.ring(self.rnd, g["R"], g["h"]); self.rings.pop(0)
                    self.rings.append(self.new(self.R0 + self.n * self.GAP)); self.kick = 1; self.broke += 1
                    if self.broke == self.LAST:  # финал: лопаются все кольца сразу
                        for q in self.rings:
                            self.sp.ring(self.rnd, q["R"], q["h"], 60, 620)
                        self.rings = []; self.end = 1.4; return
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
            for q in range(self.HOLES):
                a = g["a"] + q * math.tau / self.HOLES; arc(L, g["R"], a + half, a + math.tau / self.HOLES - half, hsv(g["h"] + q * .12, .8 - .6 * g["hit"], v), self.TH)
        self.sp.draw(L); disc(L, self.x, self.y, self.r, (255, 255, 255)); disc(L, self.x, self.y, self.r - 4, c)


class Grow:
    """Рост: с каждым ударом шарик больше, хвост остаётся, в конце взрыв и заново."""
    fade = 1.0
    R, COPY, LIM, HOLLOW = 445, 1, .86, False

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
        if self.r > self.R * self.LIM:
            for _ in range(7):
                a, q = self.rnd.uniform(0, math.tau), self.rnd.uniform(0, 300)
                self.sp.burst(self.rnd, CX + q * math.cos(a), CY + q * math.sin(a), self.rnd.random(), 75, 1150)
            self.boom = 1.5

    def draw(self, L, tr, t):
        if self.boom:
            cv2.convertScaleAbs(tr.a, tr.a, .86)
        else:
            for i in range(self.COPY):  # повороты вокруг центра — узор-калейдоскоп
                q = i * math.tau / self.COPY; dx, dy = self.x - CX, self.y - CY; x, y = CX + dx * math.cos(q) - dy * math.sin(q), CY + dx * math.sin(q) + dy * math.cos(q)
                c = hsv(self.hue + t * .16 + i * .5 / self.COPY, .85)
                for z in (tr, L):
                    disc(z, x, y, self.r + 2, (8, 6, 6)); disc(z, x, y, self.r, c)
                    if self.HOLLOW and z is tr:
                        disc(z, x, y, max(2, self.r - 5), (16, 11, 11))
                disc(L, x, y, self.r, (255, 255, 255), 4)
        arc(L, self.R, 0, math.tau, hsv(self.hue + t * .16, .15 + .6 * self.hit), 8); self.sp.draw(L)


class Split:
    """Раздвоение: шариков всё больше, пока не кончится место — круг лопается, и заново."""
    fade = 0.80
    R, BALL, SWIRL = 445, 23., False

    def __init__(self, rnd):
        self.rnd = rnd; self.sp = Sparks(); self.start()

    def start(self):
        a = self.rnd.uniform(0, math.tau); self.p = np.array([[CX, CY - 120.]]); self.v = np.array([[600 * math.cos(a), 600 * math.sin(a)]])
        self.h = np.array([self.rnd.random()]); self.r = self.BALL; self.t = 0.; self.boom = 0.; self.full = 0.; self.shake = 0

    def step(self, dt):
        self.sp.step(dt); self.t += dt; self.v[:, 1] += (850 if self.boom else 0 if self.SWIRL else 850 * max(0, 1 - len(self.p) * self.r ** 2 / 143000)) * dt
        if self.boom:
            self.p += self.v * dt; self.boom -= dt
            if self.boom <= 0:
                self.start()
            return
        if self.SWIRL:  # вихрь вместо тяжести
            c = self.p - (CX, CY); self.v += np.stack([-c[:, 1], c[:, 0]], 1) * 3.2 * dt - c * 1.6 * dt; s = np.hypot(self.v[:, 0], self.v[:, 1]) + 1e-6; self.v *= np.minimum(1, 820 / s)[:, None]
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
    R, r, M, FULL, HUB = 450, 21., 16, 300, 0
    N, LEN, FAT, MID = 12, (95, 215), 1.0, False  # сколько щупалец, длина (сжато, прибавка), толщина, растут ли из центра

    def __init__(self, rnd):
        self.rnd = rnd; self.sp = Sparks(); self.hue = rnd.random(); self.start()

    def start(self):
        self.hue += .23; self.t = 0.0; self.boom = 0.0; self.shake = 0.0; self.quiet = 0.0
        a = self.rnd.uniform(0, math.tau); self.p = np.array([[CX, CY - (270 if self.HUB else 0)]], float); self.v = np.array([[520 * math.cos(a), 520 * math.sin(a)]])
        self.h = np.array([self.rnd.random()]); self.cd = np.zeros(1); self.cr = np.zeros(1); self.cp = np.zeros((1, 4))
        self.limbs(); self.n = len(self.base); self.hot = np.zeros(self.n); self.mask = None; self.shape()

    def limbs(self):
        i = np.arange(self.N); a = i * math.tau / self.N; k = 0 if self.MID else self.R
        self.base = np.stack([np.cos(a) * k, np.sin(a) * k, a + (0 if self.MID else math.pi)], 1); self.ph = i % 2 * math.pi

    def bites(self, i):
        return True

    def split(self, i, a, s=520, n=9):
        """Шарик i превращается в два, разлетаются вокруг направления a."""
        hh = self.h[i] + self.rnd.uniform(.08, .3); self.cd[i] = .7; self.sp.burst(self.rnd, *self.p[i], hh, n, 330)
        o = np.array([-math.sin(a), math.cos(a)]) * 9; self.v[i] = (s * math.cos(a - .5), s * math.sin(a - .5))
        self.quiet = 0.0; self.new(self.p[i] + o, (s * math.cos(a + .5), s * math.sin(a + .5)), hh)

    def new(self, p, v, h):
        self.p = np.vstack([self.p, p]); self.v = np.vstack([self.v, v]); self.h = np.append(self.h, h)
        self.cd = np.append(self.cd, .7); self.cr = np.append(self.cr, 0.0); self.cp = np.vstack([self.cp, (0, 0, 0, 0)])

    def crush(self, dt):
        self.hub()

    def hub(self):
        """Круглая середина — препятствие."""
        if not self.HUB:
            return
        c = self.p - (CX, CY); d = np.hypot(c[:, 0], c[:, 1]) + 1e-6; o = (d < self.HUB + self.r) & (self.cr == 0)
        if o.any():
            nn = c[o] / d[o][:, None]; vn = (self.v[o] * nn).sum(1); self.v[o] -= np.where(vn < 0, 2 * vn, 0)[:, None] * nn; self.p[o] = (CX, CY) + nn * (self.HUB + self.r)

    def shape(self):
        """Точки щупалец сейчас: [щупальце, точка, xy]."""
        s = .5 + .5 * np.sin(self.t * 2.3 + self.ph); self.sq = s ** 1.6
        L = self.LEN[0] + self.LEN[1] * self.sq * min(1, self.t / 1.5); u = np.linspace(0, 1, self.M)
        a = self.base[:, 2:3] + (.35 * self.t if self.MID else 0) + (.75 * np.sin(self.t * 1.9 + self.ph[:, None] + np.arange(self.N)[:, None] * 1.3 - u * 3.2) * u + .5 * (1 - self.sq[:, None]) * u ** 2)
        d = (L / (self.M - 1))[:, None]; x = np.cumsum(np.cos(a) * d, 1) - np.cos(a) * d; y = np.cumsum(np.sin(a) * d, 1) - np.sin(a) * d
        self.q = np.stack([CX + self.base[:, 0:1] + x, CY + self.base[:, 1:2] + y], 2); self.w = (30 - 21 * u ** .8) * self.FAT

    def step(self, dt):
        self.sp.step(dt); self.t += dt; self.cd = np.maximum(0, self.cd - dt); self.hot = np.maximum(0, self.hot - 3 * dt)
        self.p += self.v * dt; self.v[:, 1] += (700 if self.boom else 260 * max(0, 1 - 1.3 * len(self.p) / self.FULL)) * dt
        if self.boom:
            self.boom -= dt
            if self.boom <= 0:
                self.start()
            return
        self.quiet += dt
        if self.quiet > 8 and len(self.p) < 8:  # давно никто не попался — влетает ещё один шарик (никого не притягиваем)
            self.quiet = 0.0; a = self.rnd.uniform(0, math.tau); q = np.array([CX + 230 * math.cos(a), CY + 230 * math.sin(a)]); h = self.rnd.random()
            self.sp.burst(self.rnd, *q, h, 30, 380); a = self.rnd.uniform(0, math.tau); self.new(q, (560 * math.cos(a), 560 * math.sin(a)), h)
        self.shape(); Q = self.q.reshape(-1, 2); W_ = np.broadcast_to(self.w, (self.n, self.M)).ravel()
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
        for i in range(self.N):
            hot = self.hot[i]; c = self.hue + i % 2 * .10
            for g, (k, sat, val) in enumerate(((1.18, .9, .28), (1, .82 - .5 * hot, .62 + .38 * hot))):  # тёмная обводка, потом тело
                for u in np.linspace(0, self.M - 1.001, 34):
                    a = int(u); f = u - a; x, y = self.q[i, a] * (1 - f) + self.q[i, a + 1] * f; w = self.w[a] * (1 - f) + self.w[a + 1] * f
                    disc(L, x + ox, y + oy, w * k, hsv(c + .10 * u / self.M, sat, val * (.75 + .25 * u / self.M)))
            for a in range(1, self.M - 1, 2):  # присоски
                T = self.q[i, a + 1] - self.q[i, a - 1]; T = T / (np.hypot(*T) + 1e-6); w = self.w[a]
                x, y = self.q[i, a] + (-T[1] * w * .38, T[0] * w * .38); disc(L, x + ox, y + oy, w * .30, hsv(c + .06, .35, .95))
        if self.HUB:  # голова осьминога
            c = self.hue + .02
            for q, v in ((6, .28), (0, .72)):
                disc(L, CX + ox, CY + oy, self.HUB + q, hsv(c, .8, v))
            blink = .15 if self.t % 3.1 < .13 else 1
            for e in (-1, 1):
                oval(L, CX + e * self.HUB * .38 + ox, CY - 6 + oy, 17, 19 * blink, 0, (255, 255, 255))
                if blink == 1:
                    q = self.p[0] - (CX, CY); q = q / (np.hypot(*q) + 1e-6); disc(L, CX + e * self.HUB * .38 + ox + q[0] * 7, CY - 6 + oy + q[1] * 8, 9, (20, 14, 14))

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
    """Стальные клешни: раскрываются и сжимаются; пойманные шарики плющит, и каждый лопается на два.
    Расстановка — в layout(): (x, y, направление, размер, фаза) каждой клешни; остальные варианты ниже меняют только её."""
    M = 12
    HOLD = (.72, .80, .92)  # поймать, сжать до конца, отпустить (доли цикла)
    CYC, SPIN, MANY, HUB = 1.75, 0.0, 7, 0

    def layout(self):
        return [self.wall(i / 8, 1, i * 3 % 8 / 8) for i in range(8)]

    def wall(self, turn, size, phase):
        a = turn * math.tau; return math.cos(a) * self.R, math.sin(a) * self.R, a + math.pi, size, phase

    def limbs(self):
        b = np.array(self.layout(), float); self.nc = len(b); self.b0 = b; self.side = np.tile([-1., 1.], self.nc); self.old = np.ones(self.nc)
        self.S = b[:, 3]; self.base = np.repeat(b[:, :3], 2, 0); self.lag = np.zeros(self.nc)

    def shape(self):
        b, S = self.b0, self.S; h0, h1, _ = self.HOLD; p = (self.t / self.CYC + b[:, 4]) % 1; self.p1 = p
        e = np.clip(p / .42, 0, 1); e = e * e * (3 - 2 * e); snap = np.clip((p - h0) / (h1 - h0), 0, 1) ** 2
        shake = np.sin(self.t * 95 + np.arange(self.nc)) * .022 * self.lag * (snap > .15) * (snap < 1)  # с трудом сжимает полный захват
        op = .10 + .72 * e * (1 - snap) - .06 * snap + shake
        a = b[:, 2] + np.where(np.hypot(b[:, 0], b[:, 1]) > 1, .22 * np.sin(self.t * 1.3 + b[:, 4] * 9) / S, self.SPIN * self.t); self.ang = a
        arm = (62 + 48 * e * (1 - .3 * snap)) * S ** .6; d = np.stack([np.cos(a), np.sin(a)], 1)
        self.root = np.array([CX, CY]) + b[:, :2]; self.pv = self.root + d * arm[:, None]; self.mouth = self.pv + d * (88 * S)[:, None]
        u = np.linspace(0, 1, self.M); a2, o2, s2 = np.repeat(a, 2), np.repeat(op, 2), np.repeat(S, 2); st = (165 * s2 / (self.M - 1))[:, None]
        g = a2[:, None] + self.side[:, None] * (o2[:, None] + .78 - 1.62 * u); pv = np.repeat(self.pv, 2, 0)
        x = np.cumsum(np.cos(g) * st, 1) - np.cos(g) * st; y = np.cumsum(np.sin(g) * st, 1) - np.sin(g) * st
        self.q = np.stack([pv[:, :1] + x, pv[:, 1:] + y], 2); self.w = (25 * (1 - u) ** .6 * (.72 + .5 * np.sin(u * math.pi)) + 4)[None] * s2[:, None] ** .85

    def bites(self, i):
        return False

    def crush(self, dt):
        h0, h1, h2 = self.HOLD; p = self.p1
        self.hub()
        for c in range(self.nc):
            S = self.S[c]; ax = np.array([math.cos(self.ang[c]), math.sin(self.ang[c])]); la = np.array([-ax[1], ax[0]])
            if self.old[c] < h0 <= p[c]:  # щёлкнула: кто внутри — попался
                D = self.p - self.mouth[c]; d = np.hypot((D @ ax) / 1.05, D @ la); d[self.cr > 0] = 1e9
                for i in np.argsort(d)[:int(self.MANY * S ** 1.7)]:
                    if d[i] < 92 * S:
                        self.cr[i] = 1e-3; self.cp[i] = (c, np.clip(D[i] @ ax, -62 * S, 52 * S), self.ang[c], D[i] @ la)
            held = np.flatnonzero((self.cr > 0) & (self.cp[:, 0] == c))
            if h0 <= p[c] < h2:
                k = min(1, (p[c] - h0) / (h1 - h0)) ** 1.5; self.hot[c * 2:c * 2 + 2] = k * (len(held) > 0); self.lag[c] = min(1, len(held) / 8)
                for i in held:
                    z = self.mouth[c] + ax * self.cp[i, 1] + la * self.cp[i, 3] * (1 - .90 * k)
                    self.p[i] += (z - self.p[i]) * min(1, 26 * dt); self.v[i] = 0; self.cr[i] = max(1e-3, k); self.cp[i, 2] = self.ang[c]
            else:
                for i in held:
                    self.cr[i] = 0
                    if len(self.p) < self.FULL:
                        self.split(i, self.ang[c] + self.rnd.uniform(-1.1, 1.1) * (1 if S > 1.3 else .5), 560, 16)
        self.old = p.copy()

    def limbs_draw(self, L, ox, oy):
        O = np.array([ox, oy])
        for c in range(self.nc):
            i, S = c * 2, self.S[c]; z = S ** .75; hot = max(self.hot[i], self.hot[i + 1]) * .75; dark, col, lite = STEEL(.16), STEEL(.52, hot), STEEL(.95, hot * .5); v = self.pv[c] + O
            for k, cc in ((25, dark), (20, STEEL(.40, hot)), (6, STEEL(.78, hot))):
                line(L, [self.root[c] + O, v], cc, k * 2 * z)
            for j in (i, i + 1):
                P, w = self.q[j] + O, self.w[j]; T = np.gradient(P, axis=0); T /= np.hypot(T[:, 0], T[:, 1])[:, None] + 1e-6; N = np.stack([-T[:, 1], T[:, 0]], 1) * -self.side[j]
                for m in np.arange(2.5, 9.6, 1 if S > 1.5 else 2):  # зубцы с внутренней стороны
                    a = int(m); f = m - a; P0, N0, T0, w0 = (q[a] * (1 - f) + q[a + 1] * f for q in (P, N, T, w)); h = 10 * z
                    q = np.array([P0 - T0 * h + N0 * w0 * .5, P0 + N0 * (w0 + h), P0 + T0 * h + N0 * w0 * .5])
                    cv2.fillPoly(L.a, [((q * L.k + (L.ox, L.oy)) * 16).astype(np.int32)], lite, cv2.LINE_AA, SH)
                for g, o, cc in ((3.5, 0, dark), (0, 0, col), (-.42, -.30, STEEL(.74, hot))):  # обводка, металл, светлая грань
                    for u in np.linspace(0, self.M - 1.001, int(26 + 14 * (S > 1.5))):
                        a = int(u); f = u - a; ww = w[a] * (1 - f) + w[a + 1] * f; x, y = P[a] * (1 - f) + P[a + 1] * f + N[a] * ww * o
                        disc(L, x, y, ww + g if g >= 0 else ww * (1 + g), cc)
                line(L, P[1:-2] - N[1:-2] * (w[1:-2] * .55)[:, None], lite, 3 * z)
            for q, cc in ((32, dark), (28, STEEL(.62, hot)), (17, dark), (14, STEEL(.85, hot))):  # болт
                disc(L, v[0], v[1], q * z, cc)
        if self.HUB:
            for q, cc in ((4, STEEL(.14)), (0, STEEL(.46)), (-10, STEEL(.66)), (-24, STEEL(.20)), (-28, STEEL(.86))):
                disc(L, CX + ox, CY + oy, max(3, self.HUB + q), cc)


class ClawsTwo(Claws):
    """Две огромные клешни по бокам, работают по очереди и с трудом сжимают полный захват."""
    CYC, HOLD, MANY = 3.0, (.52, .80, .87), 9

    def layout(self):
        return [self.wall(0, 2.05, 0), self.wall(.5, 2.05, .5)]


class ClawsRing(Claws):
    """Весь круг в клешнях: щёлкают волной, одна за другой."""
    CYC, MANY = 1.9, 8

    def layout(self):
        return [self.wall(i / 16, .80, 1 - i / 8 % 1) for i in range(16)]


class ClawOne(Claws):
    """Одна большая клешня крутится в центре и хватает всё вокруг."""
    CYC, SPIN, MANY, HUB = 1.35, 1.35, 12, 40

    def layout(self):
        return [(0, 0, 0, 1.75, 0)]


class ClawsFour(Claws):
    """Четыре клешни растут из центра и крутятся, щёлкают парами."""
    CYC, SPIN, HUB = 1.7, .55, 46

    def layout(self):
        return [(0, 0, i * math.tau / 4, 1.32, i % 2 / 2) for i in range(4)]


class ClawsAll(Claws):
    """Клешни отовсюду: шесть от стенок и три из центра."""
    CYC, SPIN, HUB = 1.8, -.7, 34

    def layout(self):
        return [self.wall(i / 6, .95, i % 2 / 2) for i in range(6)] + [(0, 0, i * math.tau / 3, .85, i / 3 + .2) for i in range(3)]


class Press(Claws):
    """Прессы: стальные плиты по очереди сходятся в центре; кто между ними — сплющен и лопается на два."""
    M, HW, CYC, K, TURN = 13, 150, 1.6, 3, 0.0  # K — пар плит, TURN — поворот пары после удара

    def limbs(self):
        a = np.arange(2 * self.K) * math.pi / self.K + math.pi / 6; self.a0 = a; self.base = np.stack([np.cos(a) * self.R, np.sin(a) * self.R, a + math.pi], 1); self.w = np.full(self.M, 15.)
        self.old = 0.0; self.turn = 0

    def shape(self):
        p = self.t / self.CYC; self.turn = int(p) % self.K; f = p % 1; self.f = f
        if self.TURN:
            a = self.a0 + self.TURN * (int(p) + np.clip((f - .80) / .20, 0, 1) ** 2); self.base = np.stack([np.cos(a) * self.R, np.sin(a) * self.R, a + math.pi], 1)
        e = np.clip(f / .16, 0, 1) * .12 + .88 * np.clip((f - .34) / .22, 0, 1) ** 2; e = e if f < .72 else (1 - np.clip((f - .72) / .24, 0, 1) ** .7)
        a = self.base[:, 2]; ext = np.where(np.arange(2 * self.K) % self.K == self.turn, 78 + (self.R - 78 - 24) * e, 78.); self.gap = 2 * (self.R - 78 - (self.R - 78 - 24) * e - 15)
        self.dir = np.stack([np.cos(a), np.sin(a)], 1); self.pv = np.array([CX, CY]) + self.base[:, :2] + self.dir * ext[:, None]
        z = np.linspace(-1, 1, self.M) * self.HW; nn = np.stack([-self.dir[:, 1], self.dir[:, 0]], 1); self.q = self.pv[:, None] + nn[:, None] * z[None, :, None]

    def crush(self, dt):
        ax = self.dir[self.turn]; la = np.array([-ax[1], ax[0]]); c = self.p - (CX, CY); u, v = c @ ax, c @ la
        if .36 < self.f < .56 and self.gap < 330:
            for i in np.flatnonzero((self.cr == 0) & (np.abs(u) < self.gap / 2) & (np.abs(v) < self.HW - 24)):
                self.cr[i] = 1e-3
        held = np.flatnonzero(self.cr > 0)
        if self.f < .72 and len(held):
            k = max(1e-3, min(1, 1 - (self.gap - 18) / 60)); self.hot[[self.turn, self.turn + self.K]] = k
            for i in held:
                self.p[i] -= ax * u[i] * min(1, max(0, 1 - self.gap / 330) * 30 * dt); self.v[i] = 0; self.cr[i] = k; self.cp[i, 2] = math.atan2(la[1], la[0])
        else:
            for i in held:
                self.cr[i] = 0
                if len(self.p) < self.FULL:
                    self.split(i, math.atan2(la[1], la[0]) + (0 if v[i] > 0 else math.pi) + self.rnd.uniform(-.9, .9), 600, 14)

    def limbs_draw(self, L, ox, oy):
        o = np.array([ox, oy])
        for i in np.argsort(np.arange(2 * self.K) % self.K == self.turn):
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


class Saws:
    """Пила: диски режут большой шар на половинки, те на четвертинки… Самые мелкие продолжают делиться, пока круг не забьётся."""
    fade = .84
    R, BIG, MIN, MAXV, MINV, WAIT = 448, 112., 20., 520, 230, .10  # WAIT — только чтобы одно касание не считалось дважды

    def __init__(self, rnd):
        self.rnd = rnd; self.sp = Sparks(); self.hue = rnd.random(); self.start()

    def layout(self):
        """Диски сейчас: (x, y, радиус). Три по треугольнику, медленно кружат."""
        a = np.arange(3) * math.tau / 3 + self.t * .35; return np.stack([CX + 235 * np.cos(a), CY + 235 * np.sin(a), np.full(3, 52.)], 1)

    def birth(self):
        return CX, CY

    def start(self):
        self.hue += .29; self.t = 0.0; self.boom = 0.0; self.shake = 0.0; self.p = np.array([self.birth()], float); a = self.rnd.uniform(0, math.tau)
        self.v = np.array([[self.MINV * 1.3 * math.cos(a), self.MINV * 1.3 * math.sin(a)]]); self.r = np.array([self.BIG]); self.h = np.array([self.rnd.random()])
        self.cd = np.array([.6]); self.half = np.zeros(1); self.ha = np.zeros(1); self.saw = self.layout(); self.old = self.saw.copy(); self.hot = np.zeros(len(self.saw)); self.cuts = []

    def cut(self, i, k, nn, sv):
        """Разрезать шарик i диском k: половинки разлетаются в стороны от линии разреза."""
        a = math.atan2(nn[1], nn[0]); la = np.array([-nn[1], nn[0]]); r0 = self.r[i]; r = max(self.MIN, r0 / math.sqrt(2)); h = self.h[i]; p = self.p[i].copy(); s = self.MINV * (1.05 + .35 * self.rnd.random())
        self.hot[k] = 1; self.cuts.append([p[0], p[1], a, r0, 0.0]); self.sp.burst(self.rnd, *(p - nn * r0 * .7), h, int(8 + r0 / 5), 420)
        self.p[i] = p + la * r * .62; self.v[i] = la * s + nn * (s * .8 + max(0, sv @ nn)); self.r[i] = r; self.cd[i] = self.WAIT; self.half[i] = .45; self.ha[i] = a
        self.p = np.vstack([self.p, p - la * r * .62]); self.v = np.vstack([self.v, -la * s + nn * (s * .8 + max(0, sv @ nn))]); self.r = np.append(self.r, r)
        self.h = np.append(self.h, h + self.rnd.uniform(.08, .30)); self.cd = np.append(self.cd, self.WAIT); self.half = np.append(self.half, .45); self.ha = np.append(self.ha, a + math.pi)

    def bump(self, hit):
        """Столкновения шариков разного размера: крупный толкает мелкого."""
        n = len(self.p)
        if n < 2:
            return
        D = self.p[:, None] - self.p[None]; q = (D ** 2).sum(2); S = self.r[:, None] + self.r[None]; i, j = np.nonzero(np.triu(q < S ** 2, 1))
        if not len(i):
            return
        d = np.sqrt(q[i, j]) + 1e-6; nn = D[i, j] / d[:, None]; mi, mj = self.r[i] ** 2, self.r[j] ** 2; o = (S[i, j] - d) * .9; wi, wj = mj / (mi + mj), mi / (mi + mj)
        rv = ((self.v[i] - self.v[j]) * nn).sum(1); imp = np.where(rv < 0, -rv * 1.95, 0); cnt = np.maximum(1, np.bincount(i, minlength=n) + np.bincount(j, minlength=n))
        for k in (0, 1):
            self.p[:, k] += np.bincount(i, nn[:, k] * o * wi, n) - np.bincount(j, nn[:, k] * o * wj, n)
            if hit:
                self.v[:, k] += (np.bincount(i, nn[:, k] * imp * wi, n) - np.bincount(j, nn[:, k] * imp * wj, n)) / cnt

    def step(self, dt):
        self.sp.step(dt); self.t += dt; self.cd = np.maximum(0, self.cd - dt); self.half = np.maximum(0, self.half - dt); self.hot = np.maximum(0, self.hot - 3 * dt)
        for q in self.cuts:
            q[4] += dt * 4.5
        self.cuts = [q for q in self.cuts if q[4] < 1]; self.p += self.v * dt
        room = .84 * ((self.R - 5) ** 2 - .8 * (self.saw[:, 2] ** 2).sum()); fill = (self.r ** 2).sum() / room
        self.v[:, 1] += (700 if self.boom else 300 * max(0, 1 - 1.3 * fill)) * dt
        if self.boom:
            self.boom -= dt
            if self.boom <= 0:
                self.start()
            return
        self.old = self.saw; self.saw = self.layout(); sv = (self.saw[:, :2] - self.old[:, :2]) / dt
        for it in range(2 + len(self.p) // 60):
            self.bump(it == 0); c = self.p - (CX, CY); d = np.hypot(c[:, 0], c[:, 1]) + 1e-6; o = d > self.R - 5 - self.r
            if o.any():
                nn = c[o] / d[o][:, None]; vn = (self.v[o] * nn).sum(1); self.v[o] -= np.where(vn > 0, 2 * vn, 0)[:, None] * nn; self.p[o] = (CX, CY) + nn * (self.R - 5 - self.r[o])[:, None]
        for k, (x, y, R) in enumerate(self.saw):
            c = self.p - (x, y); d = np.hypot(c[:, 0], c[:, 1]) + 1e-6
            for i in np.flatnonzero(d < R + self.r):
                nn = c[i] / d[i]; self.p[i] = (x, y) + nn * (R + self.r[i]); rel = (self.v[i] - sv[k]) @ nn
                if rel < 0:
                    self.v[i] -= 2 * rel * nn
                self.v[i] += np.array([-nn[1], nn[0]]) * 60  # диск крутится и отбрасывает вбок
                if self.cd[i] == 0 and fill < 1:
                    self.cut(i, k, nn, sv[k])
        s = np.hypot(self.v[:, 0], self.v[:, 1]) + 1e-6; lo = self.MINV if fill < .6 else 0; self.v *= (np.clip(s, lo, self.MAXV) / s)[:, None]
        if fill >= 1:
            self.shake += dt
            if self.shake > 1.2:
                c = self.p - (CX, CY); self.v = c * 3.3; self.v[:, 1] -= 220; self.boom = 1.7
                for _ in range(3):
                    self.sp.ring(self.rnd, self.R, self.rnd.random(), 130, 800)

    def arms(self, L, o):
        pass

    def disk(self, L, x, y, R, hot, k):
        n = max(14, int(R / 5)); a0 = self.t * (9 if k % 2 == 0 else -9) * (90 / R) ** .5; a = a0 + np.arange(n) * math.tau / n; w = math.tau / n; sg = 1 if k % 2 == 0 else -1; T = 9 + R * .07
        pts = np.stack([np.stack([x + q * np.cos(a + sg * f * w), y + q * np.sin(a + sg * f * w)], 1) for q, f in ((R - 3, 0), (R + T, .78), (R - 1, .86))], 1).reshape(-1, 2)
        pl = lambda e: [(((np.array([x, y]) + (pts - (x, y)) * e) * L.k + (L.ox, L.oy)) * 16).astype(np.int32)]  # noqa: E731
        cv2.fillPoly(L.a, pl(1 + 4 / R), STEEL(.14), cv2.LINE_AA, SH); cv2.fillPoly(L.a, pl(1), STEEL(.86, hot), cv2.LINE_AA, SH)
        for q, v in ((.93, .50), (.88, .66), (.62, .54), (.57, .70)):
            disc(L, x, y, R * q, STEEL(v, hot * .8))
        for i in range(5):  # прорези и блик — видно вращение
            b = a0 + i * math.tau / 5; disc(L, x + R * .74 * math.cos(b), y + R * .74 * math.sin(b), R * .065, STEEL(.16))
        b = a0 * .5
        for f in (0, math.pi):
            line(L, [(x + R * .30 * math.cos(b + f), y + R * .30 * math.sin(b + f)), (x + R * .54 * math.cos(b + f), y + R * .54 * math.sin(b + f))], STEEL(.92), max(3, R * .05))
        for q, v in ((.24, .16), (.20, .78), (.09, .16)):
            disc(L, x, y, R * q, STEEL(v))

    def draw(self, L, tr, t):
        ox, oy = (self.rnd.uniform(-9, 9) * self.shake * (not self.boom) for _ in "xy")
        for i in np.argsort(-self.r):
            x, y = self.p[i]; r = self.r[i]; c = hsv(self.h[i], .78); disc(tr, x, y, r * .75, c); x += ox; y += oy; f = self.half[i] / .45
            if f > .25:  # свежая половинка: плоский срез, потом округляется
                g = 1 << SH; R0 = r * (1 + .28 * f); da = self.ha[i] - math.pi / 2; q = np.linspace(-math.pi / 2, math.pi / 2, 22); side = 1 if self.v[i] @ np.array([-math.sin(self.ha[i]), math.cos(self.ha[i])]) > 0 else -1
                e = self.ha[i] + side * math.pi / 2; fl = 1 - f * .8; P = np.stack([np.cos(q), np.sin(q)], 1); B = np.stack([-np.cos(q[::-1]) * fl, np.sin(q[::-1])], 1); P = np.vstack([P, B]) * R0; ca, sa = math.cos(e), math.sin(e)
                P = np.stack([x + P[:, 0] * ca - P[:, 1] * sa, y + P[:, 0] * sa + P[:, 1] * ca], 1); P = ((P * L.k + (L.ox, L.oy)) * g).astype(np.int32)
                cv2.fillPoly(L.a, [P], c, cv2.LINE_AA, SH); cv2.polylines(L.a, [P], True, (255, 255, 255), 2, cv2.LINE_AA, SH)
            else:
                disc(L, x, y, r + 2, (8, 6, 6)); disc(L, x, y, r, c); disc(L, x - r * .3, y - r * .35, r * .24, hsv(self.h[i], .2))
        if not self.boom:
            self.arms(L, np.array([ox, oy]))
            for k, (x, y, R) in enumerate(self.saw):
                self.disk(L, x + ox, y + oy, R, self.hot[k] * .8, k)
            if self.CLIP:
                if getattr(self, "mask", None) is None:
                    m = Canvas(np.zeros_like(L.a)); disc(m, CX, CY, self.R, (255, 255, 255)); self.mask = m.a
                cv2.bitwise_and(L.a, self.mask, L.a)
            arc(L, self.R, 0, math.tau, hsv(self.hue, .5, .92), 9)
        for x, y, a, r, q in self.cuts:  # вспышка разреза
            d = np.array([math.cos(a), math.sin(a)]) * r * (1.5 + q); line(L, [(x - d[0], y - d[1]), (x + d[0], y + d[1])], hsv(0, 0, 1 - q), 9 * (1 - q) + 1)
        self.sp.draw(L)

    CLIP = False


class SawGiant(Saws):
    """Одна огромная пила разъезжает по кругу."""
    BIG, MAXV, MINV = 104., 640, 300

    def layout(self):
        return np.array([[CX + 215 * math.sin(self.t * .83), CY + 215 * math.sin(self.t * 1.21), 112.]])

    def birth(self):
        return CX, CY - 300


class SawRim(Saws):
    """Пилы ползут по краю круга."""
    CLIP = True

    def layout(self):
        a = np.arange(6) * math.tau / 6 + self.t * .45; return np.stack([CX + self.R * np.cos(a), CY + self.R * np.sin(a), np.full(6, 62.)], 1)


class SawSwing(Saws):
    """Пилы на рычагах качаются из центра."""
    BIG = 96.

    def layout(self):
        a = np.array([math.pi / 2, -math.pi / 2]) + 1.25 * math.sin(self.t * 1.15) + self.t * .25; q = 262 + 45 * math.sin(self.t * .8); return np.stack([CX + q * np.cos(a), CY + q * np.sin(a), np.full(2, 66.)], 1)

    def birth(self):
        return CX + 290, CY

    def arms(self, L, o):
        for x, y, _ in self.saw:
            for w, v in ((44, .14), (34, .42), (10, .80)):
                line(L, [np.array([CX, CY]) + o, np.array([x, y]) + o], STEEL(v), w)
        for q, v in ((38, .14), (33, .60), (18, .18), (13, .86)):
            disc(L, CX + o[0], CY + o[1], q, STEEL(v))


class Battle:
    """Битва цветов: шарики каждой команды перекрашивают чужие плитки. Захватил много — получил ещё шарик, поймал звезду — закрасил большой кусок.
    Команда без земли вылетает, последняя заливает весь круг. Кольцо снаружи — у кого сколько земли."""
    fade = .80
    R, TEAMS, SHAPE, r = 424, 2, "square", 21.
    LIFE = 15.0  # после этого времени лидер красит шире, чтобы бой не затянулся

    def __init__(self, rnd):
        self.rnd = rnd; self.sp = Sparks(); self.hue = rnd.random(); self.map = None; self.cent = self.tiles(); self.start()

    def tiles(self):
        """Центры плиток и карта «точка поля -> номер плитки»."""
        yy, xx = np.mgrid[0:H, 0:W].astype(np.float32); dx, dy = xx - CX, yy - CY; rr = np.hypot(dx, dy); R = self.R
        if self.SHAPE == "darts":  # кирпичики по кругу
            ring = np.minimum((rr / (R / 9)).astype(int), 8); cnt = np.array([1, 6, 12, 18, 24, 30, 36, 42, 48]); base = np.concatenate([[0], np.cumsum(cnt)[:-1]])
            an = (np.arctan2(dy, dx) + math.pi) / math.tau; idx = base[ring] + ((an + ring * .013) % 1 * cnt[ring]).astype(int)
        else:
            q = 38 if self.SHAPE == "square" else 42; pts = []
            for j in range(-14, 15):
                for i in range(-14, 15):
                    x, y = (i * q, j * q) if self.SHAPE == "square" else ((i + j % 2 / 2) * q, j * q * .866)
                    if self.SHAPE == "glass":
                        x += self.rnd.uniform(-.42, .42) * q; y += self.rnd.uniform(-.42, .42) * q
                    if math.hypot(x, y) < R + q:
                        pts.append((x, y))
            pts = np.array(pts, np.float32)
            if self.SHAPE == "square":
                gx, gy = np.round(dx / q).astype(int), np.round(dy / q).astype(int); look = -np.ones((60, 60), int)
                for n, (x, y) in enumerate(pts):
                    look[int(round(y / q)) + 30, int(round(x / q)) + 30] = n
                idx = look[np.clip(gy + 30, 0, 59), np.clip(gx + 30, 0, 59)]
            else:  # ближайший центр
                best = np.full((H, W), 1e9, np.float32); idx = np.zeros((H, W), int)
                for n, (x, y) in enumerate(pts):
                    x0, x1, y0, y1 = (int(max(0, v)) for v in (CX + x - q * 1.5, CX + x + q * 1.5, CY + y - q * 1.5, CY + y + q * 1.5))
                    d = (dx[y0:y1, x0:x1] - x) ** 2 + (dy[y0:y1, x0:x1] - y) ** 2; b = best[y0:y1, x0:x1]; m = d < b; b[m] = d[m]; idx[y0:y1, x0:x1][m] = n
        idx[rr > R] = -1; use, inv = np.unique(idx, return_inverse=True); inv = inv.reshape(idx.shape) - (1 if use[0] == -1 else 0); self.idx = inv; n = inv.max() + 1
        ok = inv >= 0; c = np.bincount(inv[ok], minlength=n); return np.stack([np.bincount(inv[ok], xx[ok], n) / c, np.bincount(inv[ok], yy[ok], n) / c], 1)

    def start(self):
        T = self.TEAMS; self.t = 0.0; self.win = None; self.end = 0.0; self.boom = 0; n = len(self.cent); turn = self.rnd.uniform(0, math.tau)
        a = (np.arctan2(self.cent[:, 1] - CY, self.cent[:, 0] - CX) - turn) % math.tau; self.own = np.minimum((a / math.tau * T).astype(int), T - 1)
        self.glow = np.zeros(n); self.star = []; self.next = 1.2; self.wave = []; self.got = np.zeros(T); self.balls = []; self.alive = [True] * T; self.th = np.array([k / T for k in range(T)]); self.share = np.bincount(self.own, minlength=T) / n
        for k in range(T):
            b = turn + (k + .5) * math.tau / T
            for q in (250, 160)[:2 if T < 5 else 1]:
                self.add(k, CX + q * math.cos(b), CY + q * math.sin(b))

    def add(self, k, x, y):
        a = self.rnd.uniform(0, math.tau); self.balls.append([k, x, y, math.cos(a), math.sin(a)])

    def paint(self, k, x, y, rad):
        d = np.hypot(self.cent[:, 0] - x, self.cent[:, 1] - y); m = (d < rad) & (self.own != k); self.own[m] = k; self.glow[m] = 1; self.got[k] += m.sum() * .4

    def color(self, k, s=.80, v=1.0):
        return hsv(self.hue + self.th[k], s, v)

    def step(self, dt):
        self.sp.step(dt); self.t += dt; self.glow = np.maximum(0, self.glow - 3.2 * dt); now = np.bincount(self.own, minlength=self.TEAMS) / len(self.own); self.share += (now - self.share) * min(1, 6 * dt)
        if self.win is not None:
            self.end += dt; d = np.hypot(self.cent[:, 0] - CX, self.cent[:, 1] - CY); m = (d < self.end * 620) & (self.own != self.win); self.own[m] = self.win; self.glow[m] = 1
            if self.end > 1.7 and not self.boom:
                self.boom = 1
                for i in range(0, len(self.cent), 3):
                    self.sp.burst(self.rnd, *self.cent[i], self.hue + self.th[self.win] + self.rnd.uniform(-.05, .05), 3, 900)
            if self.end > 3.0:
                self.start()
            return
        self.wave = [(k, x, y, q + dt * 2.2, R) for k, x, y, q, R in self.wave if q < 1]
        if len(self.star) < 2 and self.t > self.next:
            self.next = self.t + self.rnd.uniform(.8, 1.8)
            a, q = self.rnd.uniform(0, math.tau), self.R * .82 * math.sqrt(self.rnd.random()); self.star.append((CX + q * math.cos(a), CY + q * math.sin(a), self.t))
        for q in list(self.star):
            for b in self.balls:
                if math.hypot(b[1] - q[0], b[2] - q[1]) < self.r + 38:
                    R = 120 + min(100, 3.5 * self.t); self.paint(b[0], *q[:2], R); self.wave.append((b[0], *q[:2], 0.0, R)); self.sp.burst(self.rnd, *q[:2], self.hue + self.th[b[0]], 90, 800); self.star.remove(q); break
        speed = (470 + 9 * self.t) * dt; A = np.arange(12) * math.tau / 12; ca, sa = np.cos(A), np.sin(A); new = []
        for b in self.balls:
            k = b[0]; b[1] += b[3] * speed; b[2] += b[4] * speed; dx, dy = b[1] - CX, b[2] - CY; d = math.hypot(dx, dy)
            if d > self.R - self.r:
                nx, ny = dx / d, dy / d; q = b[3] * nx + b[4] * ny; b[1], b[2] = CX + nx * (self.R - self.r), CY + ny * (self.R - self.r)
                if q > 0:
                    j = self.rnd.uniform(-.25, .25); b[3] -= 2 * q * nx; b[4] -= 2 * q * ny; b[3], b[4] = b[3] * math.cos(j) - b[4] * math.sin(j), b[3] * math.sin(j) + b[4] * math.cos(j)
            X = np.clip(b[1] + ca * self.r, 0, W - 1).astype(int); Y = np.clip(b[2] + sa * self.r, 0, H - 1).astype(int); t = self.idx[Y, X]; m = (t >= 0) & (self.own[np.maximum(t, 0)] != k)
            if m.any():
                nx, ny = -ca[m].sum(), -sa[m].sum(); q = math.hypot(nx, ny)
                for i in set(t[m][np.argsort(-(ca[m] * b[3] + sa[m] * b[4]))][:2].tolist()):
                    self.own[i] = k; self.glow[i] = 1; self.got[k] += 1
                if self.t > self.LIFE and k == np.bincount(self.own, minlength=self.TEAMS).argmax():
                    self.paint(k, b[1], b[2], 50 + 3 * (self.t - self.LIFE))
                if self.rnd.random() < .5:
                    self.sp.burst(self.rnd, b[1], b[2], self.hue + self.th[k], 3, 200)
                if q > .3:
                    nx, ny = nx / q, ny / q; q = b[3] * nx + b[4] * ny
                    if q < 0:
                        b[3] -= 2 * q * nx; b[4] -= 2 * q * ny
                j = self.rnd.uniform(-.10, .10); b[3], b[4] = b[3] * math.cos(j) - b[4] * math.sin(j), b[3] * math.sin(j) + b[4] * math.cos(j)
        late = self.t > self.LIFE; cnt = np.bincount(self.own, minlength=self.TEAMS); lead = int(cnt.argmax()); have = [sum(b[0] == k for b in self.balls) for k in range(self.TEAMS)]
        for k in range(self.TEAMS):
            if self.alive[k] and self.got[k] >= 85 + 25 * have[k] and have[k] < 7:  # награда за захват
                self.got[k] = 0
                if late and k != lead:
                    continue
                b = next(q for q in self.balls if q[0] == k); new.append((k, b[1], b[2])); self.sp.burst(self.rnd, b[1], b[2], self.hue + self.th[k], 40, 450)
            if self.alive[k] and cnt[k] < (.10 if late else .05) * 2 / max(2, self.TEAMS * .6) * len(self.own):  # земли не осталось — вылет
                self.alive[k] = False; foe = [q for q in self.balls if q[0] != k]
                for b in self.balls:
                    if b[0] == k:
                        self.sp.burst(self.rnd, b[1], b[2], self.hue + self.th[k], 70, 700)
                self.balls = foe; m = np.flatnonzero(self.own == k)
                for i in m:
                    o = [j for j in range(self.TEAMS) if self.alive[j]]; self.own[i] = min(o, key=lambda j: min(math.hypot(b[1] - self.cent[i, 0], b[2] - self.cent[i, 1]) for b in self.balls if b[0] == j)); self.glow[i] = 1
        for q in new:
            self.add(*q)
        left = [k for k in range(self.TEAMS) if self.alive[k]]
        if len(left) == 1 or cnt.max() > .84 * len(self.own):
            self.win = int(cnt.argmax()); self.balls = [b for b in self.balls if b[0] == self.win]

    def draw(self, L, tr, t):
        if self.map is None:  # карта под размер картинки и тёмные швы между плитками
            h, w = L.a.shape[:2]; X = np.clip(((np.arange(w) - L.ox) / L.k).round().astype(int), 0, W - 1); Y = ((np.arange(h) - L.oy) / L.k).round().astype(int); m = self.idx[np.clip(Y, 0, H - 1)][:, X]; m[(Y < 0) | (Y >= H)] = -1
            e = np.zeros((h, w), np.uint8); e[:, 1:] |= m[:, 1:] != m[:, :-1]; e[1:] |= m[1:] != m[:-1]; e = cv2.dilate(e, np.ones((3, 3), np.uint8)); e = 255 - cv2.GaussianBlur(e * 215, (0, 0), .8 * max(.5, L.k)); self.map = (m + 1).astype(np.int32); self.seam = cv2.merge([e] * 3)
        if not self.boom:
            base = np.array([self.color(k, .82, .50) for k in range(self.TEAMS)], float)[self.own]; hot = np.array([self.color(k, .35, 1) for k in range(self.TEAMS)], float)[self.own]; g = self.glow[:, None] * .85
            lut = np.zeros((len(self.own) + 1, 3), np.uint8); lut[1:] = base * (1 - g) + hot * g; cv2.max(L.a, cv2.multiply(lut[self.map], self.seam, scale=1 / 255), L.a)
            a = -math.pi / 2
            for k in range(self.TEAMS):  # кольцо со счётом
                q = self.share[k] * math.tau
                if q > .03:
                    arc(L, self.R + 24, a + .012, a + q - .012, self.color(k), 16)
                a += q
        for k, x, y, q, R in self.wave:
            disc(L, x, y, R * (.3 + .8 * q), self.color(k, .4, 1 - q), 14 * (1 - q) + 2)
        for x, y, t0 in self.star if self.win is None else ():
            q = min(1, (self.t - t0) * 4); z = (36 + 4 * math.sin(self.t * 7)) * q; a = self.t * 2 + np.arange(10) * math.pi / 5; w = np.where(np.arange(10) % 2 == 0, z, z * .48)
            P = np.stack([x + w * np.cos(a), y + w * np.sin(a)], 1); disc(L, x, y, z * 1.35, (40, 40, 40))
            cv2.fillPoly(L.a, [((P * L.k + (L.ox, L.oy)) * 16).astype(np.int32)], (120, 235, 255), cv2.LINE_AA, SH); line(L, P, (255, 255, 255), 4, True)
        for k, x, y, *_ in self.balls:
            c = self.color(k, .55); disc(tr, x, y, self.r * .8, c); disc(L, x, y, self.r + 3, (10, 8, 8)); disc(L, x, y, self.r, (255, 255, 255)); disc(L, x, y, self.r - 5, self.color(k))
        self.sp.draw(L)


# ---------- вариации: в программе видна только общая идея, вариант выбирается наугад при монтаже ----------

class PressCross(Press):
    """Две пары широких плит крест-накрест."""
    K, HW, CYC = 2, 205, 1.7


class PressSpin(Press):
    """Одна пара огромных плит, после каждого удара поворачивается."""
    K, HW, CYC, TURN = 1, 235, 1.7, math.pi / 3


class Octopus(Tentacles):
    """Осьминог в центре."""
    N, LEN, HUB, MID, FAT = 8, (150, 190), 66, True, 1.05


class TentaclesMany(Tentacles):
    """Много тонких щупалец по всему кругу."""
    N, LEN, FAT = 20, (70, 150), .68


class SplitBig(Split):
    BALL = 36.


class SplitSwirl(Split):
    BALL, SWIRL = 25., True


class GrowNeon(Grow):
    HOLLOW = True


class GrowTriple(Grow):
    COPY, LIM = 3, .40


class RingsMany(Rings):
    COUNT, R0, GAP, TH = 13, 112, 28, 5


class RingsTwo(Rings):
    COUNT, R0, GAP, TH, HOLES = 6, 125, 62, 13, 2


class BattleHex(Battle):
    """Три команды на сотах."""
    TEAMS, SHAPE = 3, "hex"


class BattleGlass(Battle):
    """Шесть команд на осколках."""
    TEAMS, SHAPE = 6, "glass"


class BattleDarts(Battle):
    """Четыре команды на мишени."""
    TEAMS, SHAPE = 4, "darts"


SCENES = {"claws": ((Claws, ClawsTwo, ClawsRing, ClawOne, ClawsFour, ClawsAll), "Клешни"), "press": ((Press, PressCross, PressSpin), "Прессы"),
          "tentacles": ((Tentacles, Octopus, TentaclesMany), "Щупальца"), "split": ((Split, SplitBig, SplitSwirl), "Раздвоение"),
          "saw": ((Saws, SawGiant, SawRim, SawSwing), "Пила"), "grow": ((Grow, GrowNeon, GrowTriple), "Рост"),
          "rings": ((Rings, RingsMany, RingsTwo), "Кольца"), "battle": ((Battle, BattleHex, BattleGlass, BattleDarts), "Битва цветов")}


def render(name, out, seconds, height=H, seed=None, start=0.0, width=W, variant=0, tick=None):
    """Рисует сцену в файл без звука. start — сколько секунд сцены пропустить.
    Начинает с варианта variant; как только сцена закончилась взрывом, идёт другой случайный вариант той же идеи."""
    from util import NO_WINDOW, check_cancel, ffmpeg_bin
    rnd = random.Random(seed); kinds = SCENES[name][0]
    k = min(width / W, height / H)

    def scene(v, old=None):
        q = kinds[v](rnd); q.bw, q.bh, q.over = width / 2 / k, height / 2 / k, False
        if old:
            q.hue = getattr(old, "hue", 0) + rnd.uniform(.25, .6)
            q.sp.p = old.sp.p
        q.start = lambda: setattr(q, "over", True)  # вместо «заново» — сигнал сменить вариант
        return q
    sc = scene(variant); seen = [variant]
    tr = Canvas(np.zeros((height, width, 3), np.uint8))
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
                tick(max(0, f) / (seconds * FPS)) if tick else check_cancel()
            for _ in range(SUB):
                sc.step(1 / FPS / SUB)
                if sc.over:
                    skip = seen[-2:] if len(kinds) > 3 else seen[-1:]; seen.append(rnd.choice([v for v in range(len(kinds)) if v not in skip] or [0]))
                    sc = scene(seen[-1], sc)  # наугад, но не то, что только что было
            fade = sc.fade
            if fade < 1:
                cv2.convertScaleAbs(tr.a, tr.a, fade); cv2.subtract(tr.a, (1, 1, 1, 0), tr.a)  # без серых следов
            L = Canvas(cv2.convertScaleAbs(tr.a, None, .55 if fade < 1 else .8)); sc.draw(L, tr, f / FPS + start)
            if f < 0:
                continue
            g = cv2.GaussianBlur(cv2.resize(L.a, small, interpolation=cv2.INTER_AREA), (0, 0), 7 * width / W)
            g = cv2.resize(g, (width, height), interpolation=cv2.INTER_LINEAR)
            k = .3 if fade >= 1 else .6 / (1 + len(getattr(sc, "p", ())) / 70)
            p.stdin.write(cv2.add(cv2.add(bg, L.a), cv2.convertScaleAbs(g, None, k)).tobytes())
        p.stdin.close(); ok = p.wait() == 0
    finally:
        if not ok:
            p.kill(); p.wait()
            if os.path.exists(out):
                os.remove(out)
    if not ok:
        raise RuntimeError("не получилось записать видео с шариками")


# ---------- запас готовых видео: рисуем заранее (кнопка «Подготовить заранее») или по ходу монтажа, потом берём случайный кусок ----------
POOL = 3  # сколько готовых видео копить на сцену (внутри каждого вариации сменяют друг друга)
REV = 3  # поднять, если сцены переделали: старый запас сотрётся
LENGTH = 60  # длина одного видео; если ролик длиннее, оно идёт по кругу
TALL = 1220  # рисуем с запасом по высоте: одно видео подходит под любую «Высоту стримера»
_LOCK = threading.Lock()  # по одному: рисование и так занимает процессор


def _dir():
    from util import WORK
    d = os.path.join(WORK, "balls"); os.makedirs(d, exist_ok=True); return d


def _stock(name, height=None):
    """Готовые видео сцены: [(файл, длина, первый вариант)]. Имя: r<версия>_<сцена>_<высота>_<длина>_<вариант>_<время>.mp4"""
    out, base = [], os.path.join(_dir(), f"r{REV}_{name}_")
    for f in glob.glob(glob.escape(base) + "*.mp4"):
        try:
            h, ln, v = map(int, f[len(base):].split("_")[:3])
        except ValueError:
            continue
        if h in (TALL, height) and v < len(SCENES[name][0]):
            out.append((f, ln, v))
    return out


def need(name):
    return max(POOL, len(SCENES[name][0]))


def missing(names):
    """Чего не хватает для полного запаса: [(сцена, вариант)]."""
    out = []
    for n in names:
        have = [q[2] for q in _stock(n)]; left = need(n) - len(have)
        new = [v for v in range(len(SCENES[n][0])) if v not in have] + list(range(len(SCENES[n][0])))
        out += [(n, v) for v in new[:max(0, left)]]
    return out


def make(name, variant, tick=None):
    out = os.path.join(_dir(), f"r{REV}_{name}_{TALL}_{LENGTH}_{variant}_{int(time.time() * 1000)}.mp4"); tmp = out + ".tmp"
    render(name, tmp, LENGTH, TALL, variant=variant, tick=tick)
    os.replace(tmp, out)
    return out


def cleanup(tmp_age=12 * 3600):
    """Видео прежних версий сцен и недорисованное больше не нужны."""
    for f in glob.glob(os.path.join(glob.escape(_dir()), "*.mp4*")):
        if not os.path.basename(f).startswith(tuple(f"r{REV}_{n}_" for n in SCENES)) or f.endswith(".tmp") and time.time() - os.path.getmtime(f) > tmp_age:
            try:
                os.remove(f)
            except OSError:
                pass


def background(name, seconds, height, ready_first=False):
    """Путь к видео со сценой и случайное начало. Запас растёт постепенно: пока готовых мало — рисуем новое, потом чаще берём готовое.
    ready_first — запас готовит кнопка, поэтому на монтаже ничего не рисуем, если есть хоть одно готовое."""
    from util import log
    cleanup()
    with _LOCK:
        fit = _stock(name, height)
        if len(fit) >= need(name) or fit and ready_first or len(fit) >= 2 and random.random() < .5:
            f, ln, _ = random.choice(fit)
            return f, random.uniform(0, max(0.0, ln - seconds - .5))
        have = [q[2] for q in fit]; kinds = range(len(SCENES[name][0]))
        log(f"Рисую новый фон с шариками «{SCENES[name][1]}» (потом буду брать готовые)…")
        return make(name, random.choice([v for v in kinds if v not in have] or kinds)), 0.0


def pause_flag():
    return os.path.join(_dir(), "pause")


def _worker(name, variant):
    """Отдельный процесс для подготовки: не тормозит окно. Пока есть файл pause — ждёт. Программу закрыли — печатать некуда, выходит сам."""
    def tick(q):
        print(f"@@{q:.3f}", flush=True)
        while os.path.exists(pause_flag()):
            time.sleep(.5)
            print(f"@@{q:.3f}", flush=True)
    make(name, variant, tick)


if __name__ == "__main__":
    import sys
    _worker(sys.argv[1], int(sys.argv[2]))
