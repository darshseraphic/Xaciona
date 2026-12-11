# PG-2.8 — Launcher Integration

**Status:** Implemented; Windows runtime acceptance pending  
**Scope:** Explicit PostgreSQL provisioning entry point; no application database cutover.

## Windows provisioning command

From the XACIONA project root, run:

```bat
start.bat --prepare-postgresql
```

The ordinary command remains:

```bat
start.bat
```

The ordinary launch path is intentionally unchanged and continues to run the
existing application using SQLite. PostgreSQL provisioning is opt-in during
PG-2; it does not run automatically during ordinary application startup.

## Provisioning workflow

The batch launcher delegates to:

```text
scripts/database/windows/ensure-postgresql.ps1
```

The orchestrator performs the following sequence:

1. Requests Windows administrator elevation before performing any provisioning
   actions. It checks that the elevated process uses the same Windows SID as the
   initiating process, because PG-2.7 credentials use DPAPI `CurrentUser` scope.
2. Runs the read-only PostgreSQL detector.
3. If PostgreSQL is missing, resolves and verifies the pinned EDB installer,
   then invokes the unattended installer. If an exact XACIONA-managed instance
   is already detected, it reuses it and skips installer download/execution.
4. Rejects ambiguous, incompatible, incomplete, unverified or non-XACIONA
   installations. It does not silently adopt another PostgreSQL instance.
5. Ensures the exact XACIONA Windows service is running and passes its readiness,
   loopback-only and SCRAM checks.
6. Runs the idempotent XACIONA database/role initializer.
7. Verifies that the DPAPI bootstrap, application and migrator credential files
   plus their non-secret index exist in the current user's protected secrets
   directory.
8. Runs a final read-only service health check.

The launcher returns exit code `0` only when the orchestration workflow reports
success. Provisioning errors return a non-zero exit code. The launcher does not
uninstall PostgreSQL, delete clusters, rotate existing credentials, modify
SQLite data, or change the active application database backend.

## Windows identity requirement

The process must elevate under the same Windows account that initiated
provisioning. If UAC is satisfied using credentials for a different Windows
account, the elevated worker refuses to continue. This is deliberate: DPAPI
`CurrentUser` secrets created under a different account would not be available
to the account that subsequently runs XACIONA.

The provisioning command requires 64-bit Windows PowerShell and a supported
64-bit Windows host. The PowerShell process is started with
`-NoProfile -ExecutionPolicy Bypass` for this invocation only; no machine-wide
execution-policy setting is changed.

## Linux and macOS

The existing `start.sh` application launch path remains unchanged. The explicit
command:

```sh
./start.sh --prepare-postgresql
```

prints a Windows-only support message and reports whether `pg_ctl` or `psql` is
available on `PATH`. It does not invoke a package manager, change services,
create databases, write credentials or alter application configuration. Native
Linux/macOS provisioning is outside PG-2's current implementation scope.

## Application database status after PG-2.8

A successful provisioning run means PostgreSQL infrastructure and the XACIONA
bootstrap database/roles are prepared for the later backend work. It does not
mean the FastAPI application is using PostgreSQL. The active application
backend remains SQLite until PostgreSQL connectivity, schema/migration support
and application-module compatibility are delivered and accepted in subsequent
phases.

## Acceptance still required

The following need execution on a supported Windows host/VM:

- `start.bat --prepare-postgresql` on a clean machine, including UAC, installer
  download/signature validation and unattended installation.
- Re-running the command to confirm idempotency and credential preservation.
- Reusing an existing exact XACIONA-managed PostgreSQL service.
- Safe rejection of ambiguous, incompatible or unrelated PostgreSQL instances.
- Final verification that SQLite database files, uploaded files and existing
  security keys are unchanged.

Structural Python tests and Pester syntax tests are not substitutes for these
Windows runtime checks.
