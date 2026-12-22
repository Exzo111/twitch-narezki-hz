"""Нейросеть на выбор: ChatGPT, Claude, Gemini, DeepSeek, Grok или любая другая с таким же адресом, как у OpenAI (OpenRouter, Ollama, LM Studio).

Что она делает: выбирает моменты и границы роликов (pick.py) и подсказывает, где на экране вебка, если программа сама не уверена (scene.py).
За лицом программа следит сама, на компьютере: это нужно делать по 5 раз в секунду, отправлять столько кадров в сеть долго и дорого.

Имена моделей часто меняются, поэтому список спрашиваем у самого сервиса и берём самую новую подходящую."""
import base64
import json
import re

from util import log

PROVIDERS = {
    "openai": {"name": "ChatGPT", "url": "https://api.openai.com/v1", "site": "https://platform.openai.com/api-keys",
               "best": [r"^gpt-(\d+(?:\.\d+)?)-sol$", r"^gpt-(\d+(?:\.\d+)?)$"], "default": "gpt-6.2-sol", "vision": True},
    "claude": {"name": "Claude", "url": "https://api.anthropic.com/v1", "site": "https://console.anthropic.com/settings/keys",
               "best": [r"^claude-sonnet-(\d+(?:-\d+)?)(?:-\d{8})?$"], "default": "claude-sonnet-5-6", "vision": True},
    "gemini": {"name": "Gemini", "url": "https://generativelanguage.googleapis.com/v1beta/openai", "site": "https://aistudio.google.com/apikey",
               "best": [r"^gemini-(\d+(?:\.\d+)?)-flash$"], "default": "gemini-3.8-flash", "vision": True},
    "deepseek": {"name": "DeepSeek", "url": "https://api.deepseek.com", "site": "https://platform.deepseek.com/api_keys",
                 "best": [r"^deepseek-flash$", r"^deepseek-v(\d+(?:\.\d+)?)-flash$"], "default": "deepseek-flash", "vision": False},
    "grok": {"name": "Grok", "url": "https://api.x.ai/v1", "site": "https://console.x.ai",
             "best": [r"^grok-(\d+(?:\.\d+)?)$", r"^grok-(\d+(?:[.-]\d+)?)-fast(?:-non-reasoning)?$", r"^grok-(\d+(?:[.-]\d+)?)"], "default": "", "vision": True},
    "other": {"name": "Другая", "url": "", "site": "", "best": [], "default": "", "vision": True},
}
_SKIP = re.compile(r"audio|realtime|image|embed|tts|whisper|moderation|transcri|search|dall|sora|video|live|veo|imagen|aqa|codex|instruct", re.I)


def active(cfg):
    """Какая нейросеть включена или None. Раньше была только Claude: есть её ключ и выбора ещё не делали — остаётся она."""
    p = cfg.get("ai_provider")
    if p is None:
        p = "claude" if cfg.get("anthropic_api_key") else ""
    if p not in PROVIDERS:
        return None
    if p == "other":
        return p if base(cfg, p) else None
    return p if key(cfg, p) else None


def key(cfg, p):
    k = str((cfg.get("ai_keys") or {}).get(p) or "")
    return (k or (str(cfg.get("anthropic_api_key") or "") if p == "claude" else "")).strip()


def base(cfg, p):
    u = str(cfg.get("ai_url") or "").strip().rstrip("/") if p == "other" else PROVIDERS[p]["url"]
    return re.sub(r"/chat/completions$", "", u) if u.startswith(("http://", "https://")) else ""


def name(cfg):
    p = active(cfg)
    return PROVIDERS[p]["name"] if p and p != "other" else "Нейросеть"


class AiError(RuntimeError):
    pass


def _call(cfg, p, method, path, timeout, body=None):
    import requests
    k = key(cfg, p)
    head = {"x-api-key": k, "anthropic-version": "2023-06-01"} if p == "claude" else ({"Authorization": "Bearer " + k} if k else {})
    try:
        r = requests.request(method, base(cfg, p) + path, headers=head, json=body, timeout=timeout)
    except requests.RequestException as e:
        raise AiError("не ответила вовремя" if isinstance(e, requests.Timeout) else "нет связи с сервисом") from None
    if r.status_code >= 400:
        try:
            d = r.json()
            d = d[0] if isinstance(d, list) else d
            e = d.get("error")
            t = str(e.get("message") if isinstance(e, dict) else e or d)
        except Exception:
            t = r.text
        t = (t.replace(k, "<ключ>") if k else t)[:180]
        why = {401: "ключ не подходит", 402: "на счёте сервиса нет денег", 403: "нет доступа (ключ не подходит или сервис не работает в твоей стране)",
               404: "такой модели или адреса нет", 429: "превышен лимит или на счёте нет денег"}.get(r.status_code, f"ошибка {r.status_code}")
        if r.status_code == 400 and re.search(r"api.?key", t, re.I):
            why = "ключ не подходит"
        err = AiError(f"{why}: {t}")
        err.status, err.text = r.status_code, t
        raise err
    try:
        return r.json()
    except ValueError:
        raise AiError("сервис ответил не так, как ожидалось. Проверь адрес") from None


def models(cfg, p):
    """Модели, которые отдаёт сервис по этому ключу (без звуковых, картиночных и прочих неподходящих)."""
    d = _call(cfg, p, "GET", "/models" + ("?limit=100" if p == "claude" else ""), 20)
    ids = [str(m.get("id") or "").removeprefix("models/") for m in (d.get("data") or []) if isinstance(m, dict)]
    return sorted({i for i in ids if i and not _SKIP.search(i)})


def best_model(p, ids):
    ver = lambda m: tuple(int(x) for x in re.split(r"[.-]", m.group(1))) if m.groups() and m.group(1) else (0,)
    for pat in PROVIDERS[p]["best"]:
        hit = [(ver(m), i) for i in ids for m in [re.match(pat, i)] if m]
        if hit:
            return max(hit)[1]
    d = PROVIDERS[p]["default"]
    return d if d in ids or not ids else ids[0]


_auto = {}


def model(cfg, p):
    """Выбранная модель; «авто» — самая новая подходящая из списка сервиса."""
    m = str((cfg.get("ai_models") or {}).get(p) or "").strip()
    if m:
        return m
    if p not in _auto:
        try:
            _auto[p] = best_model(p, models(cfg, p))
        except AiError as e:
            if getattr(e, "status", 0) in (401, 403) or not PROVIDERS[p]["default"]:
                raise
            return PROVIDERS[p]["default"]
    if not _auto[p]:
        raise AiError("не нашёл подходящей модели, выбери её в настройках")
    return _auto[p]


def ask(cfg, prompt, images=(), timeout=180, p=None):
    """Вопрос нейросети. images — картинки jpeg (байты). Возвращает текст ответа."""
    p = p or active(cfg)
    if not p:
        raise AiError("нейросеть не подключена")
    m = model(cfg, p)
    b64 = [base64.b64encode(i).decode() for i in images]
    if p == "claude":
        content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": i}} for i in b64] + [{"type": "text", "text": prompt}]
        d = _call(cfg, p, "POST", "/messages", timeout, {"model": m, "max_tokens": 8000, "messages": [{"role": "user", "content": content}]})
        t = "".join(x.get("text", "") for x in d.get("content") or [] if x.get("type") == "text")
    else:
        content = prompt if not b64 else [{"type": "text", "text": prompt}] + [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + i}} for i in b64]
        d = _call(cfg, p, "POST", "/chat/completions", timeout, {"model": m, "messages": [{"role": "user", "content": content}]})
        t = ((d.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        if isinstance(t, list):
            t = "".join(x.get("text", "") for x in t if isinstance(x, dict))
    if not t.strip():
        raise AiError("пустой ответ")
    return re.sub(r"<think>.*?</think>", "", t, flags=re.S)


def find_json(text, kind=list):
    """Достаёт JSON из ответа: модели любят добавлять пояснения и ```json."""
    a = "[" if kind is list else "{"
    dec = json.JSONDecoder()
    best = None
    for m in re.finditer(re.escape(a), text):
        try:
            v, _ = dec.raw_decode(text[m.start():])
        except ValueError:
            continue
        if isinstance(v, kind) and (kind is dict or not v or isinstance(v[0], dict)):
            if best is None or len(v) > len(best):
                best = v
    return best


def check(cfg, p):
    """Кнопка «Проверить»: спрашиваем список моделей и задаём короткий вопрос."""
    if p not in PROVIDERS:
        return {"ok": False, "error": "Выбери нейросеть"}
    if p == "other" and not base(cfg, p):
        return {"ok": False, "error": "Впиши адрес, например http://localhost:11434/v1"}
    if p != "other" and not key(cfg, p):
        return {"ok": False, "error": "Впиши ключ"}
    _auto.pop(p, None)
    try:
        try:
            ids = models(cfg, p)
        except AiError as e:
            if getattr(e, "status", 0) != 404:  # у некоторых сервисов списка нет — не страшно, если модель вписана
                raise
            ids = []
        m = model(cfg, p)
        ask(cfg, "Ответь одним словом: готов", timeout=60, p=p)
        return {"ok": True, "models": ids, "model": m}
    except AiError as e:
        return {"ok": False, "error": f"{PROVIDERS[p]['name'] if p != 'other' else 'Нейросеть'}: {e}"}


def find_cam(cfg, frames):
    """Где вебка на кадрах стрима: (x0, y0, x1, y1) в долях кадра, или None — вебки в углу нет. frames — кадры jpeg."""
    p = active(cfg)
    if not p or not PROVIDERS[p]["vision"] or not cfg.get("ai_vision", True):
        return None
    try:
        t = ask(cfg, "Это кадры одного стрима. Если стример играет или смотрит что-то на экране, а его вебка — небольшое окно поверх этого экрана, "
                     "дай границы окна вебки. Если камера показывает самого стримера на весь кадр или вебки нет, ответь null. "
                     'Ответь ТОЛЬКО JSON: {"webcam": [левый, верхний, правый, нижний]} в целых числах от 0 до 1000 от ширины и высоты кадра, или {"webcam": null}.',
                frames, timeout=60)
        b = (find_json(t, dict) or {}).get("webcam")
        if not isinstance(b, list) or len(b) != 4:
            return None
        x0, y0, x1, y1 = [min(1000.0, max(0.0, float(v))) / 1000 for v in b]
        return (x0, y0, x1, y1) if .06 < x1 - x0 < .55 and .06 < y1 - y0 < .75 else None
    except Exception as e:
        log(f"{name(cfg)}: вебку спросить не получилось ({str(e)[:120]})")
        return None
