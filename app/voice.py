"""Чей голос звучит: самого стримера или кого-то ещё (видео, которое он смотрит, игра, гость, озвучка донатов).

Модель CAM++ из проекта 3D-Speaker (Apache-2.0) превращает две секунды звука в «отпечаток» голоса: 1 час — около минуты на процессоре.
Отпечаток стримера запоминаем в temp/voices.json. В первый раз узнаём его по прошлым роликам: голос, который есть почти во всех.
Нет роликов — берём самый частый голос этого стрима. Не уверены — возвращаем None, и отбор идёт как раньше.
"""
import glob
import hashlib
import os
import subprocess
import urllib.request
import wave

import numpy as np

from util import NO_WINDOW, OUTPUT, ROOT, WORK, check_cancel, ffmpeg_bin, log, read_json, write_json

NET = os.path.join(ROOT, "tools", "voice", "campplus.onnx")
URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
       "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx")
SHA = "53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b"
VOICES = os.path.join(WORK, "voices.json")
SR, WIN = 16000, 2  # окно 2 секунды, шаг — секунда
SAME = .42  # один человек: .55–.8, разные: до .35 (проверено на стримах whyousolonely и tsunavohka)


def ensure(tick=None):
    """Скачивает модель (28 МБ, один раз)."""
    if os.path.exists(NET):
        return
    os.makedirs(os.path.dirname(NET), exist_ok=True)
    log("Скачиваю модель, которая узнаёт голос стримера (28 МБ, один раз)…")
    h, got, part = hashlib.sha256(), 0, NET + ".part"
    try:
        with urllib.request.urlopen(urllib.request.Request(URL, headers={"User-Agent": "StreamClipper"}), timeout=40) as r, open(part, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            while True:
                check_cancel()
                b = r.read(1 << 18)
                if not b:
                    break
                f.write(b)
                h.update(b)
                got += len(b)
                if tick and total:
                    tick(got / total)
        if h.hexdigest() != SHA:
            raise RuntimeError("файл модели скачался с ошибкой")
        os.replace(part, NET)
    finally:
        if os.path.exists(part):
            os.remove(part)


def _filters(n=80, nfft=512):
    mel = lambda f: 1127 * np.log(1 + f / 700)  # noqa: E731
    edge = np.linspace(mel(20), mel(SR / 2), n + 2)
    m = mel(np.arange(nfft // 2 + 1) * SR / nfft)
    d = np.diff(edge)
    return np.maximum(0, np.minimum((m[None] - edge[:-2, None]) / d[:-1, None], (edge[2:, None] - m[None]) / d[1:, None])).astype(np.float32)


_FB = _filters()
_WIN = ((.5 - .5 * np.cos(2 * np.pi * np.arange(400) / 399)) ** .85).astype(np.float32)


def _feats(x):
    """Мел-полосы, как в Kaldi: окно 25 мс, шаг 10 мс."""
    fr = np.lib.stride_tricks.sliding_window_view(x, 400)[::160].astype(np.float32)
    fr = fr - fr.mean(axis=1, keepdims=True)
    fr = np.concatenate([fr[:, :1] * .03, fr[:, 1:] - .97 * fr[:, :-1]], axis=1) * _WIN
    p = np.abs(np.fft.rfft(fr, 512)) ** 2
    return np.log(np.maximum(p.astype(np.float32) @ _FB.T, 1.1920929e-07))


class _Net:
    def __init__(self):
        import onnxruntime as ort
        so = ort.SessionOptions()
        so.intra_op_num_threads = max(1, min(8, (os.cpu_count() or 4) // 2))
        so.log_severity_level = 3
        self.net = ort.InferenceSession(NET, so, providers=["CPUExecutionProvider"])

    def prints(self, x):
        """Отпечатки голоса для каждой секунды: массив (секунд, 192); тишина — нули."""
        n = max(0, len(x) // SR - WIN + 1)
        out = np.zeros((n, 192), np.float32)
        loud = [i for i in range(n) if float(np.sqrt((x[i * SR:(i + WIN) * SR] ** 2).mean())) > .0056]
        for k in range(0, len(loud), 16):
            ids = loud[k:k + 16]
            f = np.stack([_feats(x[i * SR:(i + WIN) * SR]) for i in ids])
            e = self.net.run(None, {"x": f - f.mean(axis=1, keepdims=True)})[0]
            out[ids] = e / np.maximum(np.linalg.norm(e, axis=1, keepdims=True), 1e-9)
        return out


def _main(E, place):
    """Голос, который встречается в наибольшем числе разных мест (place — номер места каждого отпечатка): (отпечаток, доля речи, доля мест)."""
    ok = np.abs(E).sum(axis=1) > 0
    E, place = E[ok], place[ok]
    if len(E) < 40:
        return None
    if len(E) > 4000:
        s = np.linspace(0, len(E) - 1, 4000).astype(int)
        E, place = E[s], place[s]
    near = E @ E.T > .5
    many = np.array([len(np.unique(place[r])) for r in near]) + near.mean(axis=1)
    m = near[int(np.argmax(many))]
    for _ in range(5):
        c = E[m].mean(axis=0)
        c /= np.linalg.norm(c)
        if (E @ c > .5).sum() < 10:
            break
        m = E @ c > .5
    mine = E @ c > SAME
    return c, float(mine.mean()), len(np.unique(place[mine])) / len(np.unique(place))


def _from_clips(net, nick):
    """Голос стримера по его прошлым роликам."""
    fs = glob.glob(os.path.join(glob.escape(os.path.join(OUTPUT, nick)), "*", ".projects", "*", "source.mp4"))
    fs = sorted(fs, key=os.path.getmtime, reverse=True)[:60]
    fs = fs[::max(1, len(fs) // 24)]
    if len(fs) < 6:
        return None
    E, place = [], []
    for i, f in enumerate(fs):
        check_cancel()
        r = subprocess.run([ffmpeg_bin(), "-v", "error", "-i", f, "-vn", "-t", "60", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"], stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW, timeout=120)
        e = net.prints(np.frombuffer(r.stdout[:len(r.stdout) // 2 * 2], np.int16).astype(np.float32) / 32768)
        E.append(e)
        place.append(np.full(len(e), i))
    got = _main(np.concatenate(E), np.concatenate(place))
    return got if got and got[1] >= .25 and got[2] >= .6 else None


def listen(wav_path, nick, tick=None):
    """Насколько в каждую секунду слышно самого стримера, 0 или 1 (-1 — тишина). None — его голос пока не знаем."""
    net = _Net()
    E = []
    with wave.open(wav_path, "rb") as w:
        total, pos, step = w.getnframes() // SR, 0, 120
        while pos < total:
            check_cancel()
            w.setpos(pos * SR)
            x = np.frombuffer(w.readframes((step + WIN - 1) * SR), np.int16).astype(np.float32) / 32768
            E.append(net.prints(x)[:step])
            pos += step
            if tick:
                tick(min(1.0, pos / total))
    E = np.concatenate(E) if E else np.zeros((0, 192), np.float32)
    if len(E) < 60:
        return None
    here = _main(E, np.arange(len(E)) // 60)
    known = _known(net, nick, here, E)
    if known is None:
        return None
    s = E @ known > SAME
    quiet = np.abs(E).sum(axis=1) == 0
    out = np.where(s | np.r_[False, s[:-1]], 1.0, 0.0)  # секунду накрывают два окна
    out[quiet & np.r_[True, quiet[:-1]]] = -1
    return out


def _known(net, nick, here, E):
    """Отпечаток голоса стримера: запомненный, по прошлым роликам или главный голос этого стрима. Заодно уточняем запомненный."""
    d = read_json(VOICES, None) or {}
    me = d.get(nick) or {}
    v = np.array(me["v"], np.float32) if len(me.get("v") or []) == 192 else None
    if v is None and nick:
        got = _from_clips(net, nick)
        v = got[0] if got else None
        me = {"n": 3 if got else 0}
    strong = here is not None and here[1] >= .35 and here[2] >= .6
    if v is None:
        if not strong:
            return None
        v, me = here[0], {"n": 1}
    else:
        part = float((E @ v > SAME).sum() / max(1, (np.abs(E).sum(axis=1) > 0).sum()))
        if here is not None and float(here[0] @ v) > .75:  # тот же голос — уточняем
            v = v * me.get("n", 1) + here[0]
            v /= np.linalg.norm(v)
            me = {"n": min(8, me.get("n", 1) + 1)}
        elif part < .04 and strong:  # запомненного голоса нет вовсе, зато есть другой главный: два стрима подряд — значит, запомнили не того
            alt = np.array(me.get("alt") or np.zeros(192), np.float32)
            if float(alt @ here[0]) > .75:
                v, me = here[0], {"n": 1}
            else:
                me = {**me, "alt": [round(float(z), 4) for z in here[0]]}
                _save(d, nick, v, me)
                return None
        elif part < .04:
            return None
    _save(d, nick, v, me)
    return v


def _save(d, nick, v, me):
    if not nick:
        return
    try:
        write_json(VOICES, {**d, nick: {**me, "v": [round(float(z), 4) for z in v]}})
    except Exception as e:
        log(f"Голос стримера не запомнил: {str(e)[:80]}")
