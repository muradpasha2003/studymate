@echo off
REM Study Mate - Windows quick start (Mohamed's machine)
cd /d "%~dp0"
if not exist .venv ( py -m venv .venv )
call .venv\Scripts\activate.bat
python -m pip install -q -r requirements.txt
echo.
echo  Starting broker, backend, device simulator and vision feed...
echo  Dashboard: http://127.0.0.1:8090/   API docs: http://127.0.0.1:8090/docs
echo.
python demo.py --port 8090 --keep %*
pause
