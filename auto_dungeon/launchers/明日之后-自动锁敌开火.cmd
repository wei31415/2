@echo off
setlocal
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
title MRZH auto aim
cd /d "%~dp0"
echo [MRZH auto aim] starting...
echo Press Enter after each pass to rescan; Ctrl+C to stop.
python "%~dp0mrzh_auto_aim.py" %*
echo.
echo [script exited]
pause
