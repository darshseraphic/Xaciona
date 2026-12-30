@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title XACIONA
set "PWSH=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if /I "%PROCESSOR_ARCHITECTURE%"=="x86" if defined PROCESSOR_ARCHITEW6432 set "PWSH=%SystemRoot%\Sysnative\WindowsPowerShell\v1.0\powershell.exe"
set "PSModulePath=%SystemRoot%\System32\WindowsPowerShell\v1.0\Modules"
set "APP_EXIT=0"
set "NATIVE_OPTION="
if /I "%~1"=="--help" goto usage
if /I "%~1"=="/?" goto usage
if /I "%~1"=="--sqlite-only" goto sqlite_only
if /I "%~1"=="--compose" goto compose
if /I "%~1"=="--check" goto check
if /I "%~1"=="--status" goto status
if /I "%~1"=="--stop" goto stop
if /I "%~1"=="--prepare-postgresql" goto prepare
if /I "%~1"=="--create-admin" goto create_admin
if /I "%~1"=="--no-browser" goto no_browser
if /I "%~1"=="--lan" goto lan
if /I "%~1"=="--no-lan" goto no_lan
if /I "%~1"=="--tailscale" goto tailscale
if /I "%~1"=="--network-diagnostics" goto network_diagnostics
if /I "%~1"=="--disable-lan" goto lan_disable
if /I "%~1"=="--web-localhost" goto web_localhost
if /I "%~1"=="--trust-web-certificate" goto web_trust
if /I "%~1"=="--untrust-web-certificate" goto web_untrust
if /I "%~1"=="--rotate-web-ca" goto web_rotate
if /I "%~1"=="--web-status" goto web_status
if /I "%~1"=="--repair-web-hosts" goto hosts_setup
if /I "%~1"=="--remove-web-hosts" goto hosts_remove
if /I "%~1"=="--enable-firefox-windows-roots" goto firefox_roots_enable
if /I "%~1"=="--remove-firefox-windows-roots" goto firefox_roots_remove
if not "%~1"=="" goto usage_error
set "NATIVE_COMMAND=start"
goto bootstrap

:no_browser
set "NATIVE_COMMAND=start"
set "NATIVE_OPTION=--no-browser"
goto bootstrap
:lan
set "NATIVE_COMMAND=start"
set "NATIVE_OPTION=--lan"
goto bootstrap
:no_lan
set "NATIVE_COMMAND=start"
set "NATIVE_OPTION=--no-lan"
goto bootstrap
:tailscale
set "NATIVE_COMMAND=start"
set "NATIVE_OPTION=--tailscale"
goto bootstrap
:network_diagnostics
set "NATIVE_COMMAND=network-diagnostics"
goto control
:lan_disable
set "NATIVE_COMMAND=lan-disable"
goto control
:web_localhost
set "NATIVE_COMMAND=start"
set "NATIVE_OPTION=--web-localhost"
goto bootstrap
:web_trust
set "NATIVE_COMMAND=web-trust"
goto control
:web_untrust
set "NATIVE_COMMAND=web-untrust"
goto control
:web_rotate
set "NATIVE_COMMAND=web-rotate"
goto control
:web_status
set "NATIVE_COMMAND=web-status"
goto control
:hosts_setup
set "NATIVE_COMMAND=hosts-setup"
goto control
:hosts_remove
set "NATIVE_COMMAND=hosts-remove"
goto control
:firefox_roots_enable
set "NATIVE_COMMAND=firefox-roots-enable"
goto control
:firefox_roots_remove
set "NATIVE_COMMAND=firefox-roots-remove"
goto control
:prepare
set "NATIVE_COMMAND=prepare"
goto bootstrap
:create_admin
set "NATIVE_COMMAND=create-admin"
goto bootstrap
:bootstrap
if not "%~2"=="" goto usage_error
if not exist "%PWSH%" goto powershell_missing
echo Preparing the private XACIONA PostgreSQL runtime...
"%PWSH%" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\bootstrap\windows\bootstrap-xaciona.ps1" -RuntimeOnly
if errorlevel 1 goto bootstrap_failed
if not exist ".venv\Scripts\python.exe" goto bootstrap_failed
set "PYTHONPATH="
".venv\Scripts\python.exe" -m deployment.windows_native %NATIVE_COMMAND% %NATIVE_OPTION%
set "APP_EXIT=%ERRORLEVEL%"
goto finish

:check
if not "%~2"=="" goto usage_error
if not exist ".venv\Scripts\python.exe" (
  echo Native runtime not initialized. Run start.bat to install it.
  goto finish
)
".venv\Scripts\python.exe" -m deployment.windows_native check
set "APP_EXIT=%ERRORLEVEL%"
goto finish
:status
if not "%~2"=="" goto usage_error
set "NATIVE_COMMAND=status"
goto control
:stop
if not "%~2"=="" goto usage_error
set "NATIVE_COMMAND=stop"
goto control
:control
if not "%~2"=="" goto usage_error
if not exist ".venv\Scripts\python.exe" goto bootstrap_failed
".venv\Scripts\python.exe" -m deployment.windows_native %NATIVE_COMMAND%
set "APP_EXIT=%ERRORLEVEL%"
goto finish

:sqlite_only
if not "%~2"=="" goto usage_error
if not exist "%PWSH%" goto powershell_missing
set "XACIONA_SKIP_POSTGRESQL_SETUP=1"
set "XACIONA_DB_BACKEND=sqlite"
echo Starting the explicitly selected legacy SQLite installation...
"%PWSH%" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\bootstrap\windows\bootstrap-xaciona.ps1"
if errorlevel 1 goto bootstrap_failed
".venv\Scripts\python.exe" run.py --https --host 127.0.0.1 --no-mdns
set "APP_EXIT=%ERRORLEVEL%"
goto finish

:compose
if not "%~2"=="" goto usage_error
if not exist "%PWSH%" goto powershell_missing
"%PWSH%" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\deploy\setup.ps1"
set "APP_EXIT=%ERRORLEVEL%"
goto finish

:usage
echo Usage: start.bat [--check^|--status^|--stop^|--prepare-postgresql^|--create-admin^|--sqlite-only^|--compose]
echo Normal startup provisions or resumes a private native PostgreSQL installation.
echo --sqlite-only explicitly starts the legacy SQLite installation.
echo --compose uses the optional Docker Compose deployment.
echo --no-browser starts verified local HTTPS without opening a browser.
echo Normal startup attempts safe private LAN access in the background.
echo --lan explicitly selects or retries private LAN access.
echo --no-lan disables LAN access and remembers the preference.
echo --tailscale enables optional private Tailscale forwarding for this session.
echo --network-diagnostics inspects network access without changing settings.
echo --disable-lan removes the managed LAN firewall rules after shutdown.
echo --web-localhost explicitly selects the xaciona.localhost fallback.
echo --trust-web-certificate, --untrust-web-certificate, --rotate-web-ca and --web-status manage web trust.
echo --repair-web-hosts and --remove-web-hosts manage the exact XACIONA hosts entry with UAC consent.
echo --enable-firefox-windows-roots and --remove-firefox-windows-roots manage an optional policy.
goto finish
:usage_error
echo Unknown or extra option. Use start.bat --help.
set "APP_EXIT=2"
goto finish
:powershell_missing
echo Windows PowerShell 5.1 is required.
set "APP_EXIT=1"
goto finish
:bootstrap_failed
echo XACIONA runtime preparation failed. Review the diagnostic above.
set "APP_EXIT=1"
:finish
if not defined XACIONA_NO_PAUSE pause
exit /b %APP_EXIT%
