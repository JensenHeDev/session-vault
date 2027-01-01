@echo off
setlocal
cd /d "%~dp0"
if not exist "target\release\session-vault.exe" (
  cargo build --release --locked -j 3
  if errorlevel 1 goto failed
)
start "" /b "target\release\session-vault.exe" --desktop
if not errorlevel 1 exit /b 0
:failed
echo Session Vault needs a Rust MSVC build and Microsoft Edge WebView2.
echo Python compatibility mode: python -B -m session_vault --desktop
pause
exit /b 1
