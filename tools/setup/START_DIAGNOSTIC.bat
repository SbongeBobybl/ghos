@echo off
setlocal EnableExtensions DisableDelayedExpansion
for %%I in ("%~dp0..\..") do set "ROOT=%%~fI"
cd /d "%ROOT%"
if not exist var mkdir var
set "OUT=var\startup_diagnostic.txt"
>"%OUT%" echo V25.6 startup diagnostic - %date% %time%
>>"%OUT%" echo ============================================================

echo [1/6] Python launcher...
where py >>"%OUT%" 2>&1
where python >>"%OUT%" 2>&1

echo [2/6] Flask runtime...
if exist ".venv_runtime\Scripts\python.exe" (
  ".venv_runtime\Scripts\python.exe" -c "import sys,importlib.metadata as m; print(sys.version); print('Flask OK',m.version('flask')); import serial; print('pyserial OK',m.version('pyserial'))" >>"%OUT%" 2>&1
) else (
  >>"%OUT%" echo .venv_runtime missing
)

echo [3/6] PyTorch LSTM environment...
set "FPY="
if exist "var\forecast_python.txt" set /p FPY=<"var\forecast_python.txt"
if defined FPY (
  >>"%OUT%" echo Forecast Python: %FPY%
  if exist "%FPY%" "%FPY%" "scripts\check_forecast_env.py" >>"%OUT%" 2>&1
) else (
  >>"%OUT%" echo forecast_python pointer missing
)

echo [4/6] Native C++ engine...
if exist "cpp_engine\bin\hydrogen_grid_engine.exe" (
  "cpp_engine\bin\hydrogen_grid_engine.exe" --self-test >>"%OUT%" 2>&1
) else (
  >>"%OUT%" echo Windows native engine executable missing
)

echo [5/6] Current port...
if exist "var\current_port.txt" type "var\current_port.txt" >>"%OUT%"

echo [6/6] Filesystem...
>>"%OUT%" echo ROOT=%CD%
>>"%OUT%" echo ENGINE=%CD%\cpp_engine\bin\hydrogen_grid_engine.exe

echo Diagnostic complete: %CD%\%OUT%
start "" notepad "%OUT%"
pause
