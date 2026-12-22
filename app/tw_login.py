"""Вход в Twitch: некоторые записи Twitch показывает только тем, кто вошёл в аккаунт.
Окно со страницей входа открывается отдельным процессом (не мешает программе): python tw_login.py. Пароль программа не видит —
после входа забираем только пропуск (cookie auth-token) и храним его вне папки программы, чтобы он не уехал друзьям вместе с ней."""
import json
import os
import sys
import threading


def _file():
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "StreamClipper", "twitch_login.dat")


def _dpapi(data, decrypt=False):
    """Шифрование Windows: расшифрует только этот пользователь на этом компьютере."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("n", wintypes.DWORD), ("p", ctypes.c_void_p)]
    buf = ctypes.create_string_buffer(data, len(data))
    src, dst = Blob(len(data), ctypes.cast(buf, ctypes.c_void_p)), Blob()
    crypt, kernel = ctypes.WinDLL("crypt32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    f = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    f.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    f.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    if not f(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(dst)):  # 1 — без окон
        raise OSError(ctypes.get_last_error(), "DPAPI")
    try:
        return ctypes.string_at(dst.p, dst.n)
    finally:
        kernel.LocalFree(dst.p)


def load():
    """{"login", "token"} или None."""
    try:
        with open(_file(), "rb") as f:
            d = f.read()
        d = json.loads(_dpapi(d, True) if os.name == "nt" else d)
        return d if d.get("token") else None
    except Exception:
        return None


def save(login, token):
    d = json.dumps({"login": login, "token": token}).encode()
    if os.name == "nt":
        d = _dpapi(d)
    os.makedirs(os.path.dirname(_file()), exist_ok=True)
    tmp = _file() + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600), "wb") as f:
        f.write(d)
    os.replace(tmp, _file())


def forget():
    try:
        os.remove(_file())
    except OSError:
        pass


def check(token):
    """Имя аккаунта, если пропуск рабочий; None — если нет. Нет сети — исключение."""
    import requests
    r = requests.get("https://id.twitch.tv/oauth2/validate", headers={"Authorization": f"OAuth {token}"}, timeout=15)
    if r.status_code == 401:
        return None
    r.raise_for_status()
    return r.json().get("login") or None


def main():
    """Код выхода: 0 — вошёл, 2 — окно закрыли, 1 — ошибка."""
    import webview
    st = {"ok": False, "err": False}
    closed = threading.Event()
    w = webview.create_window("Вход в Twitch — StreamClipper", "https://www.twitch.tv/login", width=560, height=800)
    w.events.closed += closed.set

    def watch():
        seen = None
        while not closed.wait(1.5):
            try:
                tok = next((c["auth-token"].value for c in w.get_cookies() or [] if "auth-token" in c), None)
                if not tok or tok == seen:
                    continue
                login = check(tok)
                if not login:
                    seen = tok
                    continue
            except Exception:
                continue  # страница ещё грузится или моргнула сеть
            try:
                save(login, tok)
                st["ok"] = True
            except Exception:
                st["err"] = True
            w.destroy()
            return
    threading.Thread(target=watch, daemon=True).start()
    webview.start(private_mode=True)
    os._exit(0 if st["ok"] else 1 if st["err"] else 2)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(1)
