@echo off
rem Run ONCE (double click). Makes the bridge start by itself when you log in to Windows and restart after a failure.
rem Fill in run_bridge.bat first and check that "run_bridge.bat check" shows OK.
schtasks /Create /SC ONLOGON /TN "LiveClipperBridge" /TR "\"%~dp0run_bridge.bat\" auto" /RL LIMITED /F
if errorlevel 1 (echo Could not create the task. Try again as administrator: right click - Run as administrator.) else (echo Done. The bridge starts at every login. To remove: schtasks /Delete /TN LiveClipperBridge /F)
pause
