"""Обновление программы с GitHub: проверка версии и установка новой папки app."""
import io
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

from util import APP_DIR, NO_WINDOW, ROOT, app_version, log, set_hidden, tidy_root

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
        # через API — там версия свежая сразу после выхода (raw-ссылки GitHub кэширует минут на 5)
        req = urllib.request.Request(f"https://api.github.com/repos/{repo}/contents/app/version.txt?ref=main",
                                     headers={**UA, "Accept": "application/vnd.github.raw"})
        with urllib.request.urlopen(req, timeout=8) as r:
            remote = r.read().decode().strip()
    except Exception:
        try:
            remote = _get(f"https://raw.githubusercontent.com/{repo}/main/app/version.txt?t={int(time.time())}", 8).decode().strip()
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
        old_exe_src = _hash(os.path.join(APP_DIR, "icon.ico")) + _hash(os.path.join(APP_DIR, "launcher.cs"))
        # заменяем файлы app
        # список библиотек и номер версии — последними: если копирование прервётся, программа предложит обновиться снова и ничего не пропустит
        for name in sorted(os.listdir(new_app), key=lambda n: ["requirements.txt", "version.txt"].index(n) if n in ("requirements.txt", "version.txt") else -1):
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
                dst = os.path.join(ROOT, name)
                set_hidden(dst, False)  # в скрытый файл Windows писать не даёт — снимаем, потом спрячем снова
                shutil.copy2(os.path.join(top, name), dst)
        tidy_root()
        new_req = _read(os.path.join(APP_DIR, "requirements.txt"))
        if new_req != old_req:
            log("Обновляю библиотеки…")
            from util import requirements_for_this_pc
            pip = subprocess.run([sys.executable.replace("pythonw.exe", "python.exe"), "-m", "pip", "install", "-q",
                            "--no-cache-dir", "-r", requirements_for_this_pc(os.path.join(APP_DIR, "requirements.txt"))],
                           creationflags=NO_WINDOW)
            if pip.returncode:  # нет сети или занят файл: вернём старый список, чтобы следующее обновление попробовало ещё раз
                log("⚠ Библиотеки не обновились — программа попробует ещё раз при следующем обновлении.")
                with open(os.path.join(APP_DIR, "requirements.txt"), "w", encoding="utf-8") as f:
                    f.write(old_req)
        new_exe_src = _hash(os.path.join(APP_DIR, "icon.ico")) + _hash(os.path.join(APP_DIR, "launcher.cs"))
        exe = os.path.join(ROOT, "StreamClipper.exe")
        if os.name == "nt" and (new_exe_src != old_exe_src or not _is_csharp_exe(exe)):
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


def _is_csharp_exe(exe):
    """Старый exe был от PyInstaller — его заменяем на маленький C#-запускатель."""
    try:
        return os.path.getsize(exe) < 200_000
    except OSError:
        return False


def csc_path():
    win = os.environ.get("WINDIR", r"C:\Windows")
    for fw in ("Framework64", "Framework"):
        p = os.path.join(win, "Microsoft.NET", fw, "v4.0.30319", "csc.exe")
        if os.path.exists(p):
            return p
    return None


def rebuild_exe():
    """Собирает StreamClipper.exe из app/launcher.cs встроенным в Windows компилятором C# (с нашей иконкой)."""
    csc = csc_path()
    if not csc:
        log("Компилятор C# не найден — exe не пересобран")
        return False
    exe = os.path.join(ROOT, "StreamClipper.exe")
    tmp = exe + ".new"
    try:
        subprocess.run([csc, "/nologo", "/target:winexe", "/codepage:65001", "/optimize+",
                        "/win32icon:" + os.path.join(APP_DIR, "icon.ico"), "/r:System.Windows.Forms.dll",
                        "/out:" + tmp, os.path.join(APP_DIR, "launcher.cs")],
                       creationflags=NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        if os.path.exists(exe):
            try:
                os.replace(tmp, exe)
            except OSError:
                os.replace(exe, exe + ".old")
                os.replace(tmp, exe)
        else:
            os.replace(tmp, exe)
        make_shortcut()
        subprocess.run(["ie4uinit.exe", "-show"], creationflags=NO_WINDOW)
        log("StreamClipper.exe обновлён")
        return True
    except Exception as e:
        log(f"exe не пересобрался ({e})")
        return False


def refresh_icons():
    """Новый логотип на всех ярлыках. Windows запоминает картинку по пути к файлу и после обновления показывает старую,
    поэтому кладём иконку под новым именем, направляем ярлыки на неё и просим проводник перечитать значки."""
    src = os.path.join(APP_DIR, "icon.ico")
    h = _hash(src)[:8]
    mark = os.path.join(ROOT, "temp", "icon.txt")
    if os.name != "nt" or not h or _read(mark) == h:
        return
    try:
        if not rebuild_exe():
            log("Иконку самого StreamClipper.exe обновить не вышло, обновляю ярлыки")
        d = os.path.join(ROOT, "temp", "icons")
        os.makedirs(d, exist_ok=True)
        ico = os.path.join(d, f"streamclipper_{h}.ico")
        shutil.copy2(src, ico)
        ps = ("$w=New-Object -ComObject WScript.Shell;"
              "$dirs=@([Environment]::GetFolderPath('Desktop'),[Environment]::GetFolderPath('Programs'),"
              "[Environment]::GetFolderPath('Startup'),"
              "($env:APPDATA+'\\Microsoft\\Internet Explorer\\Quick Launch\\User Pinned\\TaskBar'));"
              "foreach($x in $dirs){if($x -and (Test-Path -LiteralPath $x)){"
              "Get-ChildItem -LiteralPath $x -Filter *.lnk|ForEach-Object{try{$s=$w.CreateShortcut($_.FullName);"
              "if($s.TargetPath -eq $env:TGT -or $_.BaseName -eq 'StreamClipper'){$s.IconLocation=$env:ICO+',0';$s.Save()}}catch{}}}}")
        subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                       env=dict(os.environ, TGT=os.path.join(ROOT, "StreamClipper.exe"), ICO=ico),
                       creationflags=NO_WINDOW, timeout=60)
        import ctypes
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)  # «значки изменились»
        with open(mark, "w", encoding="utf-8") as f:
            f.write(h)
        log("Логотип на ярлыках обновлён")
    except Exception as e:
        log(f"Логотип на ярлыках не обновился ({str(e)[:120]})")


def make_shortcut():
    """Ярлык на рабочем столе с нашей иконкой."""
    exe = os.path.join(ROOT, "StreamClipper.exe")
    ps = ("$d=[Environment]::GetFolderPath('Desktop');$s=(New-Object -ComObject WScript.Shell).CreateShortcut("
          "$d+'\\StreamClipper.lnk');$s.TargetPath=$env:TGT;$s.WorkingDirectory=$env:WD;"
          "$s.IconLocation=$env:TGT+',0';$s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], env=dict(os.environ, TGT=exe, WD=ROOT),
                   creationflags=NO_WINDOW)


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
