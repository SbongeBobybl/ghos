@echo off
setlocal EnableExtensions
cd /d "%~dp0"
call scripts\windows\launch_platform.bat
exit /b %errorlevel%
