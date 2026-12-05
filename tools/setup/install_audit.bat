@echo off
setlocal EnableExtensions
for %%I in ("%~dp0..\..") do set "ROOT=%%~fI"
cd /d "%ROOT%"
title Install Exact MILP Audit Environment
set "PY=.venv_runtime\Scripts\python.exe"
if not exist "%PY%" (
  call scripts\windows\setup_runtime.bat
  if errorlevel 1 goto :fail
)
echo Installing optional Pyomo + HiGHS mathematical certification environment...
"%PY%" -m pip install --disable-pip-version-check -r requirements\audit.txt
if errorlevel 1 goto :fail
if not exist var mkdir var
>"var\audit_ready.flag" echo pyomo-highs-audit-ready
"%PY%" -c "import pyomo.environ, highspy; print('Exact MILP audit environment ready.')"
pause
exit /b 0
:fail
echo ERROR: Exact MILP audit environment installation failed.
pause
exit /b 1
