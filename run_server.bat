@echo off
REM Study Mate - broker + backend only (hardware day). No simulators.
cd /d "%~dp0"
if not exist .venv ( py -m venv .venv )
call .venv\Scripts\activate.bat
python -m pip install -q -r requirements.txt
echo.
echo ============================================================
echo  Study Mate: MQTT broker + backend
echo  Give the ESP32 team the IPv4 address below and port 1883.
echo ============================================================
ipconfig | findstr /i "IPv4"
echo.
echo  broker : ^<that-ip^>:1883
echo  api    : http://^<that-ip^>:8080/docs
echo  dash   : http://127.0.0.1:8080/
echo ============================================================
echo.
start "studymate-broker" python tools\run_broker.py
timeout /t 3 >nul
python -m studymate
pause
