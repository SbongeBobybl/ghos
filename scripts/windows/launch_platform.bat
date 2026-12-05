@echo off
setlocal EnableExtensions
for %%I in ("%~dp0..\..") do set "ROOT=%%~fI"
cd /d "%ROOT%"
title Hydrogen Grid Platform V25.6
if not exist var mkdir var
set "PY=.venv_runtime\Scripts\python.exe"

rem Normal startup does not compile C++ or install PyTorch anymore.
rem Heavy one-time preparation belongs to FIRST_SETUP.bat.
if not exist "%PY%" goto :setup_runtime
"%PY%" -c "import flask, serial, certifi, tzdata, numpy; import paho.mqtt.client" >nul 2>&1
if errorlevel 1 goto :setup_runtime
goto :runtime_ready

:setup_runtime
call scripts\windows\setup_runtime.bat
if errorlevel 1 goto :runtime_failed

:runtime_ready
set "PORT="
for /f "delims=" %%P in ('"%PY%" "%CD%\scripts\select_port.py"') do if not defined PORT set "PORT=%%P"
if not defined PORT set "PORT=8000"
>"var\current_port.txt" echo %PORT%

set "PYTHONUNBUFFERED=1"
set "PORT=%PORT%"
set "HOST=127.0.0.1"
echo.
echo ============================================================
echo  Hydrogen Grid Platform V25.6
echo  URL: http://127.0.0.1:%PORT%/
echo  Fast startup mode: no automatic install/build tasks
echo ============================================================
echo.
"%PY%" scripts\desktop_launcher.py --port "%PORT%"
if errorlevel 1 goto :server_failed
exit /b 0

:runtime_failed
echo ERROR: Flask runtime could not be prepared.
echo Run tools\setup\START_DIAGNOSTIC.bat.
pause
exit /b 1

:server_failed
echo ERROR: Web service exited unexpectedly.
echo Run tools\setup\START_DIAGNOSTIC.bat.
pause
exit /b 1
