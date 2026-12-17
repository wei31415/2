@echo off
setlocal
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
title MRZH breadcrumbs
cd /d "%~dp0"
python "%~dp0mrzh_breadcrumbs.py" %*
echo.
pause
