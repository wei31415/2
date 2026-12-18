@echo off
setlocal
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
title MRZH Huangsha Gebi
cd /d "%~dp0"
echo [MRZH Huangsha Gebi] starting...
python "%~dp0mrzh_huangsha.py" %*
echo.
echo [script exited]
pause
