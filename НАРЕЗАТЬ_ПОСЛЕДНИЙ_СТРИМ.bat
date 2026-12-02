@echo off
chcp 65001 >nul
cd /d "%~dp0"
title StreamClipper - нарезка
set PYTHONIOENCODING=utf-8
if not exist ".venv\Scripts\python.exe" (
    echo Сначала запусти УСТАНОВКА.bat
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m pip install -q -U yt-dlp >nul 2>nul
echo Можно вставить ссылку на конкретный стрим (https://www.twitch.tv/videos/...)
set "VOD="
set /p VOD="или просто нажми Enter для последнего стрима: "
".venv\Scripts\python.exe" app\main.py %VOD%
pause
