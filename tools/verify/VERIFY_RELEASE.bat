@echo off
setlocal EnableExtensions
for %%I in ("%~dp0..\..") do set "ROOT=%%~fI"
cd /d "%ROOT%"
if exist ".venv_runtime\Scripts\python.exe" (
  ".venv_runtime\Scripts\python.exe" tools\verify\verify_release.py
) else (
  py -3 tools\verify\verify_release.py
)
pause
