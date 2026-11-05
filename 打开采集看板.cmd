@echo off
chcp 65001 >nul
title 明日之后 · 采集中控看板
echo ==========================================
echo    采集中控看板  http://127.0.0.1:8899
echo    数据源: D:\workspace2\mrzh-pkgs\state.json
echo ==========================================
echo.
echo 关闭本窗口 = 停止看板（采集脚本不受影响，照常运行）
echo.
start "" http://127.0.0.1:8899
node "D:\workspace2\mrzh-tools\dash_server.js" 8899
pause
