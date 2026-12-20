@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PY=python\python.exe"
if not exist "%PY%" set "PY=.venv\Scripts\python.exe"
title StreamClipper - нарезка
set PYTHONIOENCODING=utf-8
if not exist "%PY%" (
    echo Сначала установи программу: StreamClipperSetup.exe
    pause
    exit /b 1
)
"%PY%" -m pip install -q -U yt-dlp >nul 2>nul
echo Можно вставить ссылку на конкретный стрим (https://www.twitch.tv/videos/...)
set "VOD="
set /p VOD="или просто нажми Enter для последнего стрима: "
"%PY%" app\main.py %VOD%
pause
