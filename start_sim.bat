@echo off
cd /d "%~dp0"
echo Starting the pump.fun PAPER simulator (no real money). Close this window or press Ctrl+C to stop.
python pump_sim.py %*
pause
