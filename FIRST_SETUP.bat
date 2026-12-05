@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Hydrogen Grid Platform V25.6 - First Setup
if not exist var mkdir var

echo ============================================================
echo  Hydrogen Grid Platform V25.6 - one-time setup
echo  1/3 Flask + RS485 runtime
echo  2/3 Native C++ NSGA-II engine
echo  3/3 PyTorch LSTM environment
echo.
echo  After setup, START_PLATFORM.bat uses fast startup mode.
echo ============================================================
echo.

call scripts\windows\setup_runtime.bat
if errorlevel 1 goto :fail_runtime

echo.
echo [2/3] Preparing native C++ engine...
call cpp_engine\prepare_native_engine.bat
if errorlevel 1 goto :fail_engine

echo.
echo [3/3] Preparing PyTorch LSTM environment...
call tools\setup\install_forecast.bat
if errorlevel 1 goto :fail_forecast

echo.
echo Setup complete. Starting platform...
call scripts\windows\launch_platform.bat
exit /b %errorlevel%

:fail_runtime
echo ERROR: Flask runtime setup failed.
echo Run tools\setup\START_DIAGNOSTIC.bat.
pause
exit /b 1
:fail_engine
echo ERROR: Native C++ engine setup failed.
echo Run tools\setup\START_DIAGNOSTIC.bat.
pause
exit /b 2
:fail_forecast
echo ERROR: PyTorch LSTM setup failed.
echo Run tools\setup\REPAIR_LSTM.bat.
pause
exit /b 3
