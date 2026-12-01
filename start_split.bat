@echo off
cd /d "%~dp0"
echo Starting the divide ^& conquer PAPER bot (no real money) and the dashboard in two windows.
start "split bot (paper)" cmd /k python pump_sim.py 19k tp6 split5 fresh nodip jump50 upto21k slip10 drop5 budget20
start "dashboard" cmd /k python dashboard.py
timeout /t 4 /nobreak >nul
start "" http://127.0.0.1:8050/split
