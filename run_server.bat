@echo off
REM Study Mate - broker + backend only (hardware day).
cd /d "%~dp0"
set "PYEXE=py -3"
where py >nul 2>nul || set "PYEXE=python"
%PYEXE% tools\bootstrap.py server %*
if errorlevel 1 pause
