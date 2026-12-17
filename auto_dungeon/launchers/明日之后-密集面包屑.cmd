@echo off
setlocal
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
title MRZH dense breadcrumbs
cd /d "%~dp0"
python "%~dp0mrzh_breadcrumbs_dense.py" %*
echo.
echo [script exited]
pause
