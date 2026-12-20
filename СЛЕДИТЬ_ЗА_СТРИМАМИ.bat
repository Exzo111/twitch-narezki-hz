@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PY=python\python.exe"
if not exist "%PY%" set "PY=.venv\Scripts\python.exe"
title StreamClipper - слежу за стримами
set PYTHONIOENCODING=utf-8
if not exist "%PY%" (
    echo Сначала установи программу: StreamClipperSetup.exe
    pause
    exit /b 1
)
"%PY%" -m pip install -q -U yt-dlp >nul 2>nul
"%PY%" app\main.py --watch
pause
