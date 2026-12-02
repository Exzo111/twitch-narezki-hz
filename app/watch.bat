@echo off
chcp 65001 >nul
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
".venv\Scripts\python.exe" -m pip install -q -U yt-dlp >nul 2>nul
".venv\Scripts\python.exe" app\main.py --watch
