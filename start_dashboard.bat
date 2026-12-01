@echo off
cd /d "%~dp0"
echo Dashboard: http://127.0.0.1:8050  (opens in your browser in a few seconds). Close this window to stop it.
start "" /b cmd /c "timeout /t 3 >nul & start http://127.0.0.1:8050"
python dashboard.py
pause
