# XACIONA Windows one-click bootstrap

End users use the ordinary `start.bat` double-click path. They do not need to
run individual Python, PowerShell, PostgreSQL, SQL, or migration commands.

On supported 64-bit Windows, `start.bat` runs the following sequence:

1. `windows/ensure-python.ps1` discovers a compatible CPython 3.10–3.14
   runtime or downloads the pinned CPython 3.14.11 x64 installer, checks its
   SHA-256 and Authenticode publisher, and installs it for the current user.
2. `windows/bootstrap-xaciona.ps1` creates or reuses the project `.venv`,
   installs runtime dependencies only when the requirements hash or package
   health checks require it, and verifies imports and `pip check`.
3. Unless `--sqlite-only` was explicitly requested, the bootstrap invokes
   `scripts/database/windows/ensure-postgresql-stack.ps1`. That orchestrator
   downloads/verifies the pinned PostgreSQL installer when needed, requests a
   same-user UAC consent prompt only for administrative service operations,
   installs or safely reuses a recognized PostgreSQL 18 service, enforces
   loopback/SCRAM configuration, initializes the XACIONA database and DPAPI
   roles, validates/deploys PG-3.3, applies/verifies PG-3.4, and runs live
   transactional PG-3.5 SQL compatibility checks.
4. The bootstrap verifies the configured application backend and starts the
   app only when setup has completed successfully. SQLite remains the selected
   application backend until PG-3.6 through PG-3.9 and PG-10 acceptance are
   complete. PostgreSQL preparation does not switch application traffic.

The PostgreSQL orchestrator is idempotent: an already healthy and fully
validated installation is reused without reinstalling PostgreSQL, recreating
roles/databases, or reapplying an already-recorded migration. Recognized existing
service profiles are checked explicitly. Unknown, ambiguous, conflicting, or
unsafe cluster/service states fail closed; the script does not delete the
ProgramData legacy cluster or stop unrelated services.

`XACIONA_SKIP_POSTGRESQL_SETUP=1` is an internal escape hatch used by
`start.bat --sqlite-only`; normal double-click startup does not set it. If
PostgreSQL preparation fails, normal startup stops rather than silently
changing databases. The user can explicitly launch `start.bat --sqlite-only`
to run the existing SQLite application while PostgreSQL troubleshooting is
performed.

The bootstrap supports Windows x64 and CPython 3.10–3.14. It does not change
machine `PATH`. First-time or repair operations that create/change a Windows
service require UAC consent; the elevated process must use the same Windows
SID as the original user because DPAPI CurrentUser credentials are user-bound.

See [`../../docs/PG-ONE-CLICK-STARTUP.md`](../../docs/PG-ONE-CLICK-STARTUP.md) for
operator workflow and acceptance criteria.
