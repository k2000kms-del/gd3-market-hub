@echo off
chcp 65001 > nul
title GD 3.0 Market Hub - 대시보드 및 텔레그램 봇 실행기

echo ================================================================
echo  [GD 3.0 Market Hub] 대시보드 및 텔레그램 봇을 시작합니다...
echo ================================================================
echo.

cd /d "%~dp0"

set "PYTHONUTF8=1"
set "PY_EXE=%~dp0.venv\Scripts\python.exe"
set "ST_EXE=%~dp0.venv\Scripts\streamlit.exe"

echo [1/3] 기존 프로세스 점검 중...
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*telegram_bot_daemon.py*' -or $_.CommandLine -like '*streamlit*app.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" > nul 2>&1
timeout /t 1 /nobreak > nul

echo [2/3] 24시간 독립형 텔레그램 봇 데몬 가동 중...
start /b "" "%PY_EXE%" "%~dp0telegram_bot_daemon.py" > nul 2>&1

echo [3/3] Streamlit 대시보드 웹 서버 실행 및 브라우저 열기...
echo.
echo  * 대시보드 주소: http://localhost:8501
echo  * 이 창을 띄워두시면 실시간 시세와 텔레그램 알림이 작동합니다.
echo ================================================================
echo.

start http://localhost:8501
"%ST_EXE%" run "%~dp0streamlit_app\app.py" --server.port 8501 --server.address 127.0.0.1 --server.headless false

pause
