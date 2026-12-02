"""Обновление программы с GitHub: проверка версии и установка новой папки app."""
import io
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

from util import APP_DIR, NO_WINDOW, ROOT, app_version, log

UA = {"User-Agent": "StreamClipper-updater"}


def _ver(s):
    out = []
    for part in str(s).strip().split("."):
        try:
            out.append(int(part))
        except ValueError:
            out.append(0)
    return tuple(out)


def _get(url, timeout=15):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def check(cfg):
    """Возвращает новую версию (строку), если она есть, иначе None."""
    repo = (cfg.get("update_repo") or "").strip()
    if not repo:
        return None
    try:
        remote = _get(f"https://raw.githubusercontent.com/{repo}/main/app/version.txt", 8).decode().strip()
    except Exception:
        return None
    return remote if _ver(remote) > _ver(app_version()) else None


def apply(cfg):
    """Скачивает main-ветку репозитория и заменяет папку app (+ .bat и инструкцию). config.json не трогает."""
    repo = cfg["update_repo"].strip()
    log("Скачиваю обновление…")
    data = _get(f"https://github.com/{repo}/archive/refs/heads/main.zip", 120)
    tmp = tempfile.mkdtemp(prefix="sc_upd_")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for info in z.infolist():
                if not info.flag_bits & 0x800:  # имена без флага UTF-8 (русские названия файлов)
                    try:
                        info.filename = info.filename.encode("cp437").decode("utf-8")
                    except (UnicodeEncodeError, UnicodeDecodeError):
                        pass
                z.extract(info, tmp)
        top = next(os.path.join(tmp, d) for d in os.listdir(tmp) if os.path.isdir(os.path.join(tmp, d)))
        new_app = os.path.join(top, "app")
        if not os.path.isfile(os.path.join(new_app, "main.py")):
            raise RuntimeError("В обновлении нет папки app")

        old_req = _read(os.path.join(APP_DIR, "requirements.txt"))
        old_exe_src = _hash(os.path.join(APP_DIR, "icon.ico")) + _hash(os.path.join(APP_DIR, "launcher.py"))
        # заменяем файлы app
        for name in os.listdir(new_app):
            src = os.path.join(new_app, name)
            dst = os.path.join(APP_DIR, name)
            if os.path.isdir(src):
                shutil.rmtree(dst, ignore_errors=True)
                shutil.copytree(src, dst)
            else:
                shutil.copy2(src, dst)
        # .bat и инструкция в корне
        for name in os.listdir(top):
            if name.lower().endswith((".bat", ".txt")) and os.path.isfile(os.path.join(top, name)):
                shutil.copy2(os.path.join(top, name), os.path.join(ROOT, name))
        new_req = _read(os.path.join(APP_DIR, "requirements.txt"))
        if new_req != old_req:
            log("Обновляю библиотеки…")
            subprocess.run([sys.executable.replace("pythonw.exe", "python.exe"), "-m", "pip", "install", "-q",
                            "-r", os.path.join(APP_DIR, "requirements.txt")], creationflags=NO_WINDOW)
        new_exe_src = _hash(os.path.join(APP_DIR, "icon.ico")) + _hash(os.path.join(APP_DIR, "launcher.py"))
        if new_exe_src != old_exe_src and os.name == "nt":
            rebuild_exe()
        log(f"Обновлено до версии {app_version()}")
        return True
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _hash(p):
    import hashlib
    try:
        with open(p, "rb") as f:
            return hashlib.md5(f.read()).hexdigest()
    except OSError:
        return ""


def rebuild_exe():
    """Пересобирает StreamClipper.exe (новая иконка/запускалка)."""
    log("Пересобираю StreamClipper.exe…")
    py = sys.executable.replace("pythonw.exe", "python.exe")
    build = os.path.join(ROOT, "temp", "build")
    try:
        subprocess.run([py, "-m", "pip", "install", "-q", "pyinstaller"], creationflags=NO_WINDOW)
        subprocess.run([py, "-m", "PyInstaller", "--noconfirm", "--onefile", "--noconsole", "--name", "StreamClipper",
                        "--icon", os.path.join(APP_DIR, "icon.ico"), "--distpath", ROOT, "--workpath", build,
                        "--specpath", build, os.path.join(APP_DIR, "launcher.py")],
                       creationflags=NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # обновить кэш иконок, чтобы ярлык сразу сменил картинку
        subprocess.run(["ie4uinit.exe", "-show"], creationflags=NO_WINDOW)
    except Exception as e:
        log(f"exe не пересобрался ({e}) — иконка обновится после УСТАНОВКА.bat")


def _read(p):
    try:
        with open(p, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def restart():
    gui = os.path.join(APP_DIR, "gui.py")
    subprocess.Popen([sys.executable, gui], cwd=ROOT, creationflags=NO_WINDOW)
    os._exit(0)
