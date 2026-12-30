@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0PG94-Run-OperationsAcceptance.ps1" %*
exit /b %ERRORLEVEL%
