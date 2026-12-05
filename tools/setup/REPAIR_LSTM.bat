@echo off
setlocal EnableExtensions
for %%I in ("%~dp0..\..") do set "ROOT=%%~fI"
cd /d "%ROOT%"
title Hydrogen Grid Platform - Repair LSTM
call tools\setup\install_forecast.bat /force
if errorlevel 1 (
  echo Repair failed. See var\forecast_setup.log.
  pause
  exit /b 1
)
echo LSTM environment is ready.
pause
exit /b 0
