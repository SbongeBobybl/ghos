@echo off
setlocal EnableExtensions
for %%I in ("%~dp0..\..") do set "ROOT=%%~fI"
cd /d "%ROOT%"
set "RUNTIME=.venv_runtime\Scripts\python.exe"
set "BASE_PY="

if exist "%RUNTIME%" (
  "%RUNTIME%" -c "import flask, serial, certifi, tzdata, numpy; import paho.mqtt.client" >nul 2>&1
  if not errorlevel 1 goto :ready
)

where py >nul 2>&1
if not errorlevel 1 (
  py -3.14 -c "import sys; assert sys.version_info >= (3,11)" >nul 2>&1
  if not errorlevel 1 set "BASE_PY=py -3.14"
  if not defined BASE_PY (
    py -3 -c "import sys; assert sys.version_info >= (3,11)" >nul 2>&1
    if not errorlevel 1 set "BASE_PY=py -3"
  )
)
if not defined BASE_PY (
  where python >nul 2>&1
  if not errorlevel 1 (
    python -c "import sys; assert sys.version_info >= (3,11)" >nul 2>&1
    if not errorlevel 1 set "BASE_PY=python"
  )
)
rem A moved project can invalidate the venv launcher. Python installed from
rem python.org is often absent from PATH, so probe its standard per-user paths.
if not defined BASE_PY (
  for %%V in (314 313 312 311) do (
    if exist "%LocalAppData%\Programs\Python\Python%%V\python.exe" (
      "%LocalAppData%\Programs\Python\Python%%V\python.exe" -c "import sys; assert sys.version_info >= (3,11)" >nul 2>&1
      if not errorlevel 1 set "BASE_PY=%LocalAppData%\Programs\Python\Python%%V\python.exe"
    )
  )
)
if not defined BASE_PY goto :no_python

echo [Runtime] Creating lightweight Flask environment...
%BASE_PY% -m venv .venv_runtime
if errorlevel 1 goto :fail
"%RUNTIME%" -m pip install --disable-pip-version-check -r requirements\runtime.txt
if errorlevel 1 goto :fail

:ready
if not exist var mkdir var
>"var\runtime_ready.flag" echo flask-runtime-ready
"%RUNTIME%" -c "import sys,importlib.metadata as m; print('[Runtime] Python',sys.version.split()[0],'Flask',m.version('flask'),'pyserial',m.version('pyserial'),'tzdata',m.version('tzdata'),'certifi',m.version('certifi'))"
exit /b 0

:no_python
echo ERROR: Python 3.11 or newer was not found.
exit /b 1

:fail
echo ERROR: Lightweight runtime setup failed.
exit /b 1
