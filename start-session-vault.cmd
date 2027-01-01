@echo off
setlocal
cd /d "%~dp0"
python -B -m session_vault --open
if errorlevel 1 pause
