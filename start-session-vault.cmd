@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  python -m venv .venv
  if errorlevel 1 goto failed
)
".venv\Scripts\python.exe" -B -c "import webview" >nul 2>nul
if errorlevel 1 (
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements-desktop.txt
  if errorlevel 1 goto failed
)
start "" ".venv\Scripts\pythonw.exe" -B -m session_vault --desktop
if not errorlevel 1 exit /b 0
:failed
echo Session Vault needs Python 3.11+, WebView2 and the desktop dependencies.
pause
exit /b 1
