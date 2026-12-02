@echo off
chcp 65001 >nul
cd /d "%~dp0"
title StreamClipper - слежу за стримами
set PYTHONIOENCODING=utf-8
if not exist ".venv\Scripts\python.exe" (
    echo Сначала запусти УСТАНОВКА.bat
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m pip install -q -U yt-dlp >nul 2>nul
".venv\Scripts\python.exe" app\main.py --watch
pause
