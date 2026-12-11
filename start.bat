@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title XACIONA

rem One public entry point: Python runtime, venv, dependencies, then the app.
rem PostgreSQL remains provisioned separately while SQLite is the active backend.
if /I "%~1"=="--prepare-postgresql" goto prepare_postgresql

set "PWSH=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if /I "%PROCESSOR_ARCHITECTURE%"=="x86" if defined PROCESSOR_ARCHITEW6432 set "PWSH=%SystemRoot%\Sysnative\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%PWSH%" goto powershell_missing

echo.
echo ============================================
echo            XACIONA ONE-CLICK START
echo ============================================
echo.
"%PWSH%" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\bootstrap\windows\bootstrap-xaciona.ps1"
if errorlevel 1 goto bootstrap_failed
if not exist ".venv\Scripts\python.exe" goto runtime_missing

echo.
echo Starting XACIONA...
".venv\Scripts\python.exe" run.py --https %*
set "APP_EXIT=%ERRORLEVEL%"
echo.
if "%APP_EXIT%"=="0" (
  echo XACIONA has stopped.
) else (
  echo XACIONA stopped with exit code %APP_EXIT%.
)
goto finish

:prepare_postgresql
if not "%~2"=="" goto prepare_postgresql_usage
set "PWSH=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if /I "%PROCESSOR_ARCHITECTURE%"=="x86" if defined PROCESSOR_ARCHITEW6432 set "PWSH=%SystemRoot%\Sysnative\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%PWSH%" goto powershell_missing

echo.
echo ============================================
echo        XACIONA POSTGRESQL PREPARATION
echo ============================================
echo This developer/admin action provisions PostgreSQL infrastructure.
echo It does not switch the application away from SQLite in this PG-2 build.
echo Administrator permission may be requested through Windows UAC.
echo.
"%PWSH%" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\database\windows\ensure-postgresql.ps1"
set "PG_EXIT=%ERRORLEVEL%"
if "%PG_EXIT%"=="0" (
  echo.
  echo PostgreSQL preparation completed successfully.
) else (
  echo.
  echo PostgreSQL preparation failed with exit code %PG_EXIT%.
)
set "APP_EXIT=%PG_EXIT%"
goto finish

:prepare_postgresql_usage
echo.
echo Usage: start.bat --prepare-postgresql
echo Do not append application arguments to the provisioning command.
set "APP_EXIT=2"
goto finish

:powershell_missing
echo.
echo Windows PowerShell 5.1 was not found. XACIONA's one-click bootstrap requires it.
set "APP_EXIT=1"
goto finish

:bootstrap_failed
echo.
echo XACIONA setup could not complete. Review the error above and run start.bat again.
set "APP_EXIT=1"
goto finish

:runtime_missing
echo.
echo The XACIONA virtual environment was not created successfully.
set "APP_EXIT=1"
goto finish

:finish
if not defined XACIONA_NO_PAUSE pause
exit /b %APP_EXIT%
