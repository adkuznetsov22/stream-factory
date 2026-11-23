@echo off
rem Put the two values below between the = sign and the closing quote, no spaces, then save.
rem   run_bridge.bat check   - check the setup, nothing is published
rem   run_bridge.bat         - start the bridge
rem   run_bridge.bat auto    - start and restart by itself after any failure (used by install_autostart.bat)
rem BRIDGE_ID is the name of THIS computer; give each computer with DeadSouls its own name
set "BRIDGE_ID=pc-1"
set "CLIPPER_URL=https://72-56-20-208.sslip.io"
set "CLIPPER_BRIDGE_TOKEN=lcb_PUT_BRIDGE_TOKEN_HERE"
set "DEADSOULS_TIKTOK_API_KEY=PUT_DEADSOULS_API_KEY_HERE"

echo %CLIPPER_BRIDGE_TOKEN% | findstr /C:"PUT_BRIDGE" >nul && (echo First put the bridge token into this file with Notepad. & pause & exit /b 1)
echo %DEADSOULS_TIKTOK_API_KEY% | findstr /C:"PUT_DEADSOULS" >nul && (echo First put the DeadSouls key into this file with Notepad. & pause & exit /b 1)

cd /d "%~dp0"
if /I "%~1"=="check" (python check_setup.py & pause & exit /b 0)
if /I "%~1"=="auto" goto loop
python deadsouls_bridge.py
pause
exit /b 0
:loop
python deadsouls_bridge.py
timeout /t 15 /nobreak >nul
goto loop
