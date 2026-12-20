@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PY=python\python.exe"
if not exist "%PY%" set "PY=.venv\Scripts\python.exe"
title StreamClipper - обновление
set PYTHONIOENCODING=utf-8
echo Закрой окно StreamClipper, если оно открыто, и нажми любую клавишу...
pause >nul
taskkill /f /im pythonw.exe /fi "WINDOWTITLE eq StreamClipper*" >nul 2>nul
"%PY%" -c "import sys; sys.path.insert(0, 'app'); import updater, util; updater.apply(util.load_config()); updater.rebuild_exe()"
echo.
echo Готово. Запускай StreamClipper с рабочего стола.
pause
