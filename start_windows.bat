@echo off
REM Study Mate - full demo (no hardware needed).
cd /d "%~dp0"
set "PYEXE=py -3"
where py >nul 2>nul || set "PYEXE=python"
%PYEXE% tools\bootstrap.py demo %*
if errorlevel 1 pause
