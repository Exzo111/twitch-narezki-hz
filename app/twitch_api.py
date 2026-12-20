"""Клипы зрителей через официальное Twitch API (Helix).

Нужны свои Client ID и Client Secret с dev.twitch.tv (бесплатно, см. инструкцию в Настройках).
Без них функция просто выключена — программа работает как раньше.
"""
import datetime as dt

from util import log

_TOKEN = {}


def _token(cid, secret):
    import requests
    key = (cid, secret)
    if key in _TOKEN:
        return _TOKEN[key]
    r = requests.post("https://id.twitch.tv/oauth2/token", timeout=15,
                      data={"client_id": cid, "client_secret": secret, "grant_type": "client_credentials"})
    r.raise_for_status()
    _TOKEN[key] = r.json()["access_token"]
    return _TOKEN[key]


def _get(cid, secret, path, params):
    import requests
    r = requests.get("https://api.twitch.tv/helix/" + path, params=params, timeout=15,
                     headers={"Client-Id": cid, "Authorization": "Bearer " + _token(cid, secret)})
    r.raise_for_status()
    return r.json()


def check(cid, secret, channel):
    if not cid or not secret:
        return {"ok": False, "error": "Вставь оба ключа: Client ID и Client Secret"}
    channel = (channel or "").strip().lower() or "twitch"  # стример ещё не выбран — проверяем ключи на канале twitch
    try:
        data = _get(cid, secret, "users", {"login": channel})
        users = data.get("data") or []
        if not users:
            return {"ok": False, "error": f"Канал {channel} не найден"}
        return {"ok": True, "name": users[0].get("display_name")}
    except Exception as e:
        msg = str(e)
        if "401" in msg or "403" in msg or "oauth2/token" in msg or "invalid client" in msg.lower():
            return {"ok": False, "error": "Twitch не принял ключи — проверь, что Client ID и Client Secret скопированы целиком"}
        return {"ok": False, "error": f"Не получилось проверить ключи: {msg.split(' for url')[0]}"}


def vod_clips(cfg, channel, vod_id, vod_start_epoch, duration):
    """Клипы зрителей с этого стрима: [(секунда в записи, длина, просмотры)]."""
    cid, secret = (cfg.get("twitch_client_id") or "").strip(), (cfg.get("twitch_client_secret") or "").strip()
    if not (cid and secret and cfg.get("use_viewer_clips", True) and vod_id):
        return []
    try:
        users = _get(cid, secret, "users", {"login": channel}).get("data") or []
        if not users:
            return []
        bid = users[0]["id"]
        if vod_start_epoch:
            start = dt.datetime.fromtimestamp(vod_start_epoch, dt.timezone.utc)
        else:
            start = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=7)
        end = start + dt.timedelta(seconds=(duration or 0) + 6 * 3600)
        params = {"broadcaster_id": bid, "started_at": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                  "ended_at": end.strftime("%Y-%m-%dT%H:%M:%SZ"), "first": 100}
        out = []
        for _ in range(5):
            data = _get(cid, secret, "clips", params)
            for c in data.get("data") or []:
                if str(c.get("video_id")) == str(vod_id) and c.get("vod_offset") is not None:
                    out.append((float(c["vod_offset"]), float(c.get("duration") or 30), int(c.get("view_count") or 0)))
            cur = (data.get("pagination") or {}).get("cursor")
            if not cur:
                break
            params["after"] = cur
        log(f"Клипов зрителей с этого стрима: {len(out)}")
        return out
    except Exception as e:
        log(f"Клипы зрителей не получены ({e}) — ищу моменты без них")
        return []
