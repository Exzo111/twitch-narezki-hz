@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
cd /d "%~dp0"
title StreamClipper - установка
echo ============================================
echo   StreamClipper - установка (один раз)
echo ============================================
echo.

rem ---------- 1. Python ----------
set "PY="
where py >nul 2>nul && (py -3.11 -c "import sys" >nul 2>nul && set "PY=py -3.11")
if not defined PY if exist "%LocalAppData%\Programs\Python\Python311\python.exe" set "PY=%LocalAppData%\Programs\Python\Python311\python.exe"
if not defined PY (
    echo [1/6] Устанавливаю Python 3.11...
    winget install -e --id Python.Python.3.11 --scope user --accept-package-agreements --accept-source-agreements
    if exist "%LocalAppData%\Programs\Python\Python311\python.exe" set "PY=%LocalAppData%\Programs\Python\Python311\python.exe"
)
if not defined PY (
    echo.
    echo Не получилось установить Python автоматически.
    echo Скачай Python 3.11 с https://www.python.org/downloads/release/python-3119/
    echo при установке поставь галочку "Add python.exe to PATH", потом запусти этот файл снова.
    pause
    exit /b 1
)
echo [1/6] Python найден.

rem ---------- 2. Виртуальное окружение и библиотеки ----------
if not exist ".venv\Scripts\python.exe" (
    echo [2/6] Создаю окружение...
    %PY% -m venv .venv
)
echo [2/6] Ставлю библиотеки (yt-dlp, Whisper, OpenCV...). Это может занять 5-10 минут...
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
".venv\Scripts\python.exe" -m pip install -r app\requirements.txt
if errorlevel 1 (
    echo Ошибка при установке библиотек. Пришли Claude текст выше.
    pause
    exit /b 1
)

rem ---------- 3. FFmpeg ----------
if not exist "tools\ffmpeg\bin\ffmpeg.exe" (
    echo [3/6] Скачиваю FFmpeg...
    mkdir tools 2>nul
    powershell -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference='SilentlyContinue'; Invoke-WebRequest 'https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip' -OutFile 'tools\ffmpeg.zip'; Expand-Archive 'tools\ffmpeg.zip' 'tools\ff_tmp' -Force; $d = Get-ChildItem 'tools\ff_tmp' -Directory | Select-Object -First 1; Move-Item $d.FullName 'tools\ffmpeg'; Remove-Item 'tools\ff_tmp' -Recurse -Force; Remove-Item 'tools\ffmpeg.zip'"
)
if exist "tools\ffmpeg\bin\ffmpeg.exe" (echo [3/6] FFmpeg готов.) else (echo [3/6] Не удалось скачать FFmpeg & pause & exit /b 1)

rem ---------- 4. TwitchDownloader (чат) ----------
if not exist "tools\TwitchDownloaderCLI.exe" (
    echo [4/6] Скачиваю TwitchDownloader для чата...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference='SilentlyContinue'; $r = Invoke-RestMethod 'https://api.github.com/repos/lay295/TwitchDownloader/releases/latest'; $a = $r.assets | Where-Object { $_.name -match 'CLI' -and $_.name -match 'Windows-x64' } | Select-Object -First 1; Invoke-WebRequest $a.browser_download_url -OutFile 'tools\tdl.zip'; Expand-Archive 'tools\tdl.zip' 'tools' -Force; Remove-Item 'tools\tdl.zip'"
)
if exist "tools\TwitchDownloaderCLI.exe" (echo [4/6] TwitchDownloader готов.) else (echo [4/6] TwitchDownloader не скачался - моменты будут искаться только по звуку.)

rem ---------- 5. Шрифт и папки ----------
mkdir fonts 2>nul
mkdir "фоны" 2>nul
mkdir "готовые_ролики" 2>nul
if exist "%WINDIR%\Fonts\ariblk.ttf" copy /y "%WINDIR%\Fonts\ariblk.ttf" fonts\ >nul
echo [5/6] Папки готовы.

rem ---------- 6. StreamClipper.exe и ярлык ----------
echo [6/6] Собираю StreamClipper.exe с логотипом...
set "CSC=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if not exist "%CSC%" set "CSC=%WINDIR%\Microsoft.NET\Framework\v4.0.30319\csc.exe"
if exist "StreamClipper.exe" del /f /q "StreamClipper.exe" >nul 2>nul
if exist "%CSC%" "%CSC%" /nologo /target:winexe /codepage:65001 /optimize+ /win32icon:"%~dp0app\icon.ico" /r:System.Windows.Forms.dll /out:"%~dp0StreamClipper.exe" "%~dp0app\launcher.cs" >nul
if exist "StreamClipper.exe" (
    set "TARGET=%~dp0StreamClipper.exe"
    set "ARGS="
    set "ICO=%~dp0StreamClipper.exe,0"
) else (
    echo exe не собрался - сделаю обычный ярлык.
    set "TARGET=%~dp0.venv\Scripts\pythonw.exe"
    set "ARGS="%~dp0app\gui.py""
    set "ICO=%~dp0app\icon.ico,0"
)
powershell -NoProfile -ExecutionPolicy Bypass -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\StreamClipper.lnk'); $s.TargetPath=$env:TARGET; $s.Arguments=$env:ARGS; $s.WorkingDirectory='%~dp0'; $s.IconLocation=$env:ICO; $s.Save()"
ie4uinit.exe -show >nul 2>nul
echo [6/6] Ярлык StreamClipper на рабочем столе готов.

echo.
echo ============================================
echo   Установка закончена!
echo   Запускай StreamClipper с рабочего стола.
echo   При первой нарезке скачается модель Whisper (~1.5 ГБ).
echo ============================================
start "" "%TARGET%" %ARGS%
if not defined SC_FROM_SETUP pause
