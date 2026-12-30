@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0PG94-Run-OperationalReadiness.ps1" %*
exit /b %ERRORLEVEL%
