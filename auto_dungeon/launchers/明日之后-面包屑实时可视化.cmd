@echo off
setlocal
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
title MRZH live breadcrumb viz
cd /d "%~dp0"
python "%~dp0mrzh_breadcrumbs_viz.py" --live %*
echo.
pause
