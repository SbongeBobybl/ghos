@echo off
setlocal EnableExtensions DisableDelayedExpansion
for %%I in ("%~dp0..\..") do set "ROOT=%%~fI"
cd /d "%ROOT%"
if not exist var mkdir var
set "FORCE="
if /I "%~1"=="/force" set "FORCE=-Force"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\scripts\install_forecast.ps1" %FORCE%
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
  echo.
  echo ERROR: PyTorch LSTM setup failed. See var\forecast_setup.log.
  exit /b %RC%
)
exit /b 0
