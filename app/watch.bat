@echo off
chcp 65001 >nul
cd /d "%~dp0.."
set "PY=python\python.exe"
if not exist "%PY%" set "PY=.venv\Scripts\python.exe"
set PYTHONIOENCODING=utf-8
"%PY%" -m pip install -q -U yt-dlp >nul 2>nul
"%PY%" app\main.py --watch
