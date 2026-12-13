@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title XACIONA

rem The ordinary double-click path bootstraps Python and dependencies, then
rem automatically prepares PostgreSQL, initializes the XACIONA database,
rem validates PG-3.3, applies PG-3.4, runs PG-3.5 live checks, and starts the app.
if /I "%~1"=="--help" goto usage
if /I "%~1"=="/?" goto usage
if /I "%~1"=="--download-postgresql" goto download_postgresql
if /I "%~1"=="--prepare-postgresql" goto prepare_postgresql
if /I "%~1"=="--sqlite-only" goto sqlite_only

set "PWSH=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if /I "%PROCESSOR_ARCHITECTURE%"=="x86" if defined PROCESSOR_ARCHITEW6432 set "PWSH=%SystemRoot%\Sysnative\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%PWSH%" goto powershell_missing
set "PSModulePath=%SystemRoot%\System32\WindowsPowerShell\v1.0\Modules"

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

:download_postgresql
if not "%~2"=="" goto download_postgresql_usage
set "PWSH=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if /I "%PROCESSOR_ARCHITECTURE%"=="x86" if defined PROCESSOR_ARCHITEW6432 set "PWSH=%SystemRoot%\Sysnative\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%PWSH%" goto powershell_missing
set "PSModulePath=%SystemRoot%\System32\WindowsPowerShell\v1.0\Modules"

echo.
echo ============================================
echo       XACIONA POSTGRESQL DOWNLOAD
echo ============================================
echo Downloads and verifies the pinned installer only. Normal start.bat does this automatically when needed.
echo.
"%PWSH%" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\database\windows\resolve-installer.ps1"
set "APP_EXIT=%ERRORLEVEL%"
if "%APP_EXIT%"=="0" (
  echo PostgreSQL installer download and verification completed successfully.
) else (
  echo PostgreSQL installer download/verification failed with exit code %APP_EXIT%.
)
goto finish

:download_postgresql_usage
echo Usage: start.bat --download-postgresql
set "APP_EXIT=2"
goto finish

:prepare_postgresql
if not "%~2"=="" goto prepare_postgresql_usage
set "PWSH=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if /I "%PROCESSOR_ARCHITECTURE%"=="x86" if defined PROCESSOR_ARCHITEW6432 set "PWSH=%SystemRoot%\Sysnative\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%PWSH%" goto powershell_missing
set "PSModulePath=%SystemRoot%\System32\WindowsPowerShell\v1.0\Modules"

echo.
echo ============================================
echo    XACIONA POSTGRESQL FULL PREPARATION
echo ============================================
echo This runs the same idempotent PostgreSQL preparation used by normal double-click startup.
echo Python, database, PG-3.3, PG-3.4 and PG-3.5 checks are included.
echo.
"%PWSH%" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\bootstrap\windows\bootstrap-xaciona.ps1"
set "APP_EXIT=%ERRORLEVEL%"
if "%APP_EXIT%"=="0" echo PostgreSQL full preparation completed successfully.
goto finish

:prepare_postgresql_usage
echo Usage: start.bat --prepare-postgresql
set "APP_EXIT=2"
goto finish

:sqlite_only
if not "%~2"=="" goto sqlite_only_usage
set "XACIONA_SKIP_POSTGRESQL_SETUP=1"
set "XACIONA_DB_BACKEND=sqlite"
set "PWSH=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if /I "%PROCESSOR_ARCHITECTURE%"=="x86" if defined PROCESSOR_ARCHITEW6432 set "PWSH=%SystemRoot%\Sysnative\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%PWSH%" goto powershell_missing
set "PSModulePath=%SystemRoot%\System32\WindowsPowerShell\v1.0\Modules"

echo.
echo ============================================
echo       XACIONA SQLITE-ONLY START
echo ============================================
echo PostgreSQL preparation is skipped by explicit request. SQLite remains active.
echo.
"%PWSH%" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\bootstrap\windows\bootstrap-xaciona.ps1"
if errorlevel 1 goto bootstrap_failed
if not exist ".venv\Scripts\python.exe" goto runtime_missing
".venv\Scripts\python.exe" run.py --https
set "APP_EXIT=%ERRORLEVEL%"
goto finish

:sqlite_only_usage
echo Usage: start.bat --sqlite-only
set "APP_EXIT=2"
goto finish

:usage
echo Usage: start.bat [--help^|--download-postgresql^|--prepare-postgresql^|--sqlite-only]
echo.
echo Double-click start.bat for automatic setup and normal XACIONA startup.
echo --download-postgresql downloads/verifies only; --prepare-postgresql prepares PostgreSQL without starting the app.
echo --sqlite-only skips PostgreSQL preparation and runs the existing SQLite application.
set "APP_EXIT=0"
goto finish

:powershell_missing
echo Windows PowerShell 5.1 was not found. XACIONA's one-click bootstrap requires it.
set "APP_EXIT=1"
goto finish

:bootstrap_failed
echo.
echo XACIONA setup could not complete. Review the PostgreSQL/bootstrap error above and run start.bat again.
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
