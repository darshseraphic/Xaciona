# XACIONA Database Modernization — PG-2 Architecture and Implementation Plan

**Phase:** PG-2 — PostgreSQL Installation and Automated Initialization
**Priority:** Critical
**Status:** PG-2.1 through PG-2.10 implementation and test harness delivered; clean Windows runtime acceptance remains pending.
**Predecessor:** PG-1 — Database Architecture and Configuration Abstraction (`86962bf`)
**Milestone:** XACIONA Database Modernization — SQLite to PostgreSQL

## 1. Purpose

Build a safe, repeatable PostgreSQL provisioning system for XACIONA. On supported Windows installations, XACIONA should be able to detect an existing compatible PostgreSQL installation or download, verify, install, start and initialize one without requiring the operator to perform PostgreSQL administration manually.

The setup must be idempotent: repeated runs must detect completed work and must not reinstall PostgreSQL, recreate databases, rotate credentials or overwrite existing configuration unnecessarily.

PG-2 provisions the PostgreSQL server and the initial XACIONA database roles/database. It does **not** make PostgreSQL the active application backend. PG-1's backend manager currently rejects PostgreSQL until the connection backend and schema work are implemented. SQLite therefore remains the live application database through PG-2.

## 2. Current repository baseline

The PG-1 commit `86962bf` is present on the public `main` branch.

The current project has these relevant characteristics:

- `start.bat` is the Windows single entry point. Its PG-2.9 bootstrap provisions a compatible per-user CPython runtime when needed, creates/repairs the project `.venv`, installs requirements only when their content hash changes or health checks fail, and then starts `run.py`. PostgreSQL remains a separate explicit preparation action until the application backend is implemented.
- `start.sh` is the Linux/macOS launcher and must remain usable.
- `app/database/config.py` already defines PostgreSQL host, port, database, user, password, pool and SSL configuration.
- `app/database/manager.py` intentionally raises a clear configuration error if PostgreSQL is selected; SQLite is the only operational backend.
- `requirements.txt` does not yet include Psycopg. PG-2 should not add a Python PostgreSQL driver just to provision a server; use PostgreSQL's own command-line tools for bootstrap checks and role/database initialization.
- XACIONA stores its current database, uploaded files and security material under the configured data directory. PG-2 must not modify or delete the SQLite database, uploaded files, `totp.key`, `rate_limit.key`, `audit.key`, or TLS key material.

## 3. Scope and boundaries

### Included in PG-2

1. PostgreSQL version and installer policy for the first supported Windows automation path.
2. PostgreSQL detection and compatibility checks.
3. Secure installer download and verification.
4. Administrator elevation only for the system installation operation.
5. Unattended PostgreSQL installation and Windows service detection/startup.
6. Local-only database listener and password authentication configuration.
7. Creation/verification of the `xaciona` database and dedicated XACIONA database roles.
8. Secure generation and persistence of application database credentials.
9. Health checks, clear diagnostics, redacted logs and idempotent reruns.
10. Integration with `start.bat` through a small PowerShell orchestration entry point.
11. Linux/macOS detection and clear manual setup guidance, while keeping `start.sh` functional.
12. Automated tests and clean-machine Windows acceptance testing.

### Explicitly out of scope

- Implementing the Python PostgreSQL backend or adding Psycopg/Psycopg Pool.
- PostgreSQL application schema, PostgreSQL-specific DDL or a PostgreSQL migration runner (PG-3).
- Migrating SQLite application data to PostgreSQL.
- Switching the active application backend from SQLite to PostgreSQL.
- Changing authentication, messaging, groups, polls, file workflows or Security Layers 1–7.
- Installing Redis, LiveKit, MinIO, a message broker or other unrelated infrastructure.
- Uninstalling, upgrading, reinitializing or deleting an existing PostgreSQL cluster automatically.

## 4. Key architectural decisions

### 4.1 Installer and version policy

- Use the official EDB Windows installer for the initial Windows automation path.
- Pin an exact tested installer build in a version manifest; do not fetch an unpinned `latest` installer at runtime.
- Verify the downloaded artifact's SHA-256 against a checked-in/release-managed expected value and verify its Authenticode signature before execution. A missing hash, hash mismatch, invalid signature or unexpected signer must fail closed.
- Install only the PostgreSQL server and command-line tools required by the bootstrap process. Do not install pgAdmin or StackBuilder unless a later, explicit product requirement needs them.
- Initial Windows baseline selected: PostgreSQL 18.7, EDB packaging revision 3, Windows x64 installer `postgresql-18.7-3-windows-x64.exe`. PostgreSQL 19.0 is now the latest upstream major release, but the PostgreSQL community Windows installer matrix currently lists EDB-tested Windows platforms for PostgreSQL 18 and earlier, not 19. Use the tested PostgreSQL 18.7 installer until EDB publishes PostgreSQL 19 Windows support and XACIONA validates it.
- Pinned installer SHA-256: `9ee23b8c189ea41d04c7b65d71cdaead1ed09255ebf038cc6b36e0d1d40b5980`; published sidecar: `https://get.enterprisedb.com/postgresql/postgresql-18.7-3-windows-x64.exe.sha256`. Require Windows Authenticode status `Valid` and signer subject containing `EnterpriseDB Corporation`.
- The installer/version policy is checked in at `scripts/database/common/installer-manifest.json`; supported initial Windows targets are Windows 11 x64 desktop (EDB comparable desktop expectation), Windows Server 2025 x64 and Windows Server 2022 x64.
- The installer source, exact version, checksum, signer expectation and supported Windows versions must be documented and updated deliberately.

### 4.2 Platform support

- **Windows:** full automated detection, verified download, unattended installation, service start and database bootstrap through PowerShell, invoked by `start.bat`.
- **Linux/macOS:** `start.sh` continues to work. PG-2 detects `psql`/`pg_isready` and an available PostgreSQL service, verifies connectivity where configured, and prints platform-specific installation guidance when PostgreSQL is missing. It must not silently invoke `sudo`, `apt`, `dnf`, `brew` or other system package managers. Fully automated package-manager adapters can be added later once the supported distribution matrix is defined.

### 4.3 Safe rollout while the application still uses SQLite

PG-2 will build a real provisioning workflow, but it must not install a large database server on every existing XACIONA installation while the application cannot use PostgreSQL yet.

- Add an explicit provisioning mode, such as `start.bat --prepare-postgresql` or an equivalent documented environment/configuration switch.
- Normal application startup remains unchanged and uses SQLite by default during PG-2.
- Once the PostgreSQL backend and schema are ready in later phases, the startup preflight can become automatic for PostgreSQL deployments and PostgreSQL can become the default for new installations.
- Do not set `XACIONA_DB_BACKEND=postgresql` during PG-2; the PG-1 manager intentionally rejects that selection.

### 4.4 Reuse before install

The provisioner must discover existing local PostgreSQL installations before downloading anything.

- Detect installed binaries, server version, service name, executable/data paths, configured port and service state.
- Prefer an explicitly configured/known XACIONA instance.
- Reuse an existing instance only when it matches the exact XACIONA-managed service name, binary path, data directory and configured port, and it passes authenticated service readiness.
- Do not automatically adopt an otherwise compatible but unfamiliar PostgreSQL instance.
- If multiple instances or an unrelated service make selection ambiguous, stop with actionable instructions rather than guessing.
- Do not upgrade or replace an existing major version as a side effect of startup.
- If the configured port is occupied by a non-PostgreSQL process or an incompatible server, do not terminate it. Report the conflict; use an alternate port only through explicit configuration.

### 4.5 Local-only network exposure

For the initial single-host deployment:

- Bind PostgreSQL to loopback only (`127.0.0.1`; include `::1` only if explicitly tested/needed).
- Configure host authentication using SCRAM-SHA-256.
- Do not open a Windows Firewall rule for PostgreSQL port 5432.
- XACIONA clients continue connecting to the FastAPI application over the LAN; client devices do not connect directly to PostgreSQL.
- Remote database/TLS deployments require a separate, explicitly configured future design.

### 4.6 Database roles and least privilege

Create or verify these roles without granting the application superuser privileges:

| Role | Login | Purpose |
|---|---|---|
| `xaciona_owner` | No | Owns the XACIONA database and base `xaciona` schema; never used for direct login. |
| `xaciona_migrator` | Yes | Dedicated identity for future schema migrations; `NOINHERIT` and explicitly granted `SET ROLE xaciona_owner` without `ADMIN` or inherited privileges. |
| `xaciona_app` | Yes | Runtime identity; no superuser, role-management, database-creation or schema-owner privileges; initially `CONNECT` only. |

PG-2.6 creates or verifies the UTF-8 `xaciona` database and the base `xaciona` namespace, both owned by `xaciona_owner`. PG-3 will create the application tables, constraints and indexes and grant the precise schema/table/sequence privileges required by the runtime role.

If the database or roles already exist, inspect and validate them. Do not drop/recreate them, reset passwords or overwrite role memberships without an explicit repair/migration procedure.

### 4.7 Credential handling

- Generate high-entropy, independent passwords for the PostgreSQL bootstrap administrator and XACIONA roles.
- Never place a password in `start.bat`, source control, a normal `.env` file, command-line arguments, console output or logs.
- For the EDB installer, use its documented option-file mechanism with a temporary file protected by restrictive NTFS ACLs; remove the temporary file after use. Do not pass `--superpassword` or service passwords as visible process arguments. If a tested installer cannot consume the secret safely, use an explicit secure interactive prompt rather than weakening the secret-handling rule.
- Persist XACIONA runtime credentials in a DPAPI-protected CurrentUser store with explicit NTFS ACLs for the provisioning user and SYSTEM. PG-2.7 proves the provisioning identity can decrypt and use the credentials for database authentication. The app runtime must use that same Windows identity until a separate service-identity handoff is designed and tested.
- Keep bootstrap administrator credentials separate from application credentials. The application must never connect as PostgreSQL `postgres`.
- For Linux/macOS, do not persist plaintext credentials; require a supported OS secret store or operator-supplied environment secret until a secure native credential provider is implemented.

### 4.8 Idempotency and failure recovery

Each step must be safe to run more than once:

- Installed compatible PostgreSQL: skip download and installation.
- Running service: leave it running.
- Stopped selected service: start it and wait for readiness.
- Existing database/roles: verify and preserve them.
- Missing database/roles: create only the missing objects.
- Existing credential store: read/validate it; do not rotate credentials automatically.
- Partial/failed setup: record a redacted status and allow a safe retry.

Never run `initdb` against an existing data directory, delete a data directory, drop a database, or uninstall PostgreSQL as an automatic recovery action.

## 5. Proposed architecture

```text
start.bat
  |
  +-- normal app start --------------------------> Python / FastAPI
  |
  +-- --prepare-postgresql (PG-2 provisioning mode)
         |
         v
  scripts/database/ensure-postgresql.ps1
         |
         +--> Detect installed PostgreSQL
         |      +--> discover version / service / port / paths
         |      +--> resolve ambiguous installations safely
         |
         +--> If missing and Windows is supported
         |      +--> resolve pinned installer manifest
         |      +--> download from official EDB source
         |      +--> verify SHA-256 + Authenticode
         |      +--> request UAC only for installation
         |      +--> unattended install (server + command-line tools)
         |
         +--> Ensure selected service is running
         |      +--> wait for pg_isready
         |      +--> verify server version and loopback binding
         |
         +--> Initialize XACIONA database objects
         |      +--> secure bootstrap authentication
         |      +--> create/verify xaciona_owner
         |      +--> create/verify xaciona_migrator
         |      +--> create/verify xaciona_app
         |      +--> create/verify xaciona database
         |
         +--> Store credentials securely
         +--> Run final connectivity / privilege checks
         +--> Write redacted setup report
```

### Proposed repository layout

```text
Xaciona/
├── start.bat
├── start.sh
├── scripts/
│   └── database/
│       ├── ensure-postgresql.ps1          # orchestration entry point
│       ├── windows/
│       │   ├── detect-postgresql.ps1
│       │   ├── resolve-installer.ps1
│       │   ├── install-postgresql.ps1
│       │   ├── ensure-postgresql-service.ps1
│       │   ├── initialize-xaciona-db.ps1
│       │   └── test-postgresql.ps1
│       ├── common/
│       │   ├── database-roles.sql
│       │   └── installer-manifest.json    # pinned version, URL, SHA-256, signer
│       └── README.md
├── app/database/                          # PG-1 remains; no PG backend in PG-2
├── docs/architecture/
│   └── database-modernization-phase-2.md
└── tests/
    └── database_provisioning/
        ├── test_installer_manifest.py
        ├── test_setup_idempotency.py
        ├── test_role_database_plan.py
        └── powershell/                     # Pester tests for script behaviour
```

The exact helper-file split can be adjusted during implementation. `start.bat` must remain a small launcher; PowerShell owns Windows provisioning logic.

## 6. Implementation plan

| Step | Work | Deliverable | Acceptance gate |
|---|---|---|---|
| PG-2.1 | Confirmed Windows x64 policy; PostgreSQL 18.7-3 EDB installer pinned | `scripts/database/common/installer-manifest.json` and phase-2 documentation | Exact release, URL, checksum, expected signer and OS matrix are pinned. The EDB checksum sidecar matches; Windows Authenticode runtime confirmation remains pending. |
| PG-2.2 | Implemented read-only PostgreSQL detection | `scripts/database/windows/detect-postgresql.ps1` and common PowerShell module | Detects supported Windows hosts, registry/service/path instances, multiple clusters, version metadata, data path, port, service state, readiness and ambiguity. Windows execution tests pending. |
| PG-2.3 | Implemented verified installer acquisition; installer is cached but never executed | `scripts/database/windows/resolve-installer.ps1` | Pinned sidecar, local SHA-256 and exact Authenticode signer verification fail closed. Windows runtime download/signature tests pending. |
| PG-2.4 | Implemented elevated unattended EDB installation | `scripts/database/windows/install-postgresql.ps1` | Pinned installer is reverified; UAC only for install; protected option file; existing installs and occupied ports fail closed. Windows VM acceptance pending. |
| PG-2.5 | Implemented Windows service management and local hardening | `scripts/database/windows/ensure-postgresql-service.ps1` | Exact service/path/account validation; automatic startup; loopback-only listener; SCRAM host authentication; `pg_isready` and authenticated effective-setting checks. Windows VM acceptance pending. |
| PG-2.6 | Implemented database/role bootstrap; Windows runtime acceptance pending | `scripts/database/windows/initialize-xaciona-database.ps1` | `xaciona` database/schema and three roles exist with verified ownership, minimum privileges and working authentication. |
| PG-2.7 | Implemented DPAPI credential storage and redacted diagnostics; Windows acceptance pending | `scripts/database/windows/Xaciona.PostgreSQLCredentials.psm1` and DPAPI credential index | Application and migrator credentials are generated independently, protected with DPAPI CurrentUser, stored under restricted ACLs and never printed or passed in process arguments. |
| PG-2.8 | Integrate launchers | `start.bat --prepare-postgresql`; `start.sh` detection/guidance; `ensure-postgresql.ps1` orchestration | Implemented; supported-Windows runtime acceptance remains pending. Existing default SQLite startup remains unchanged. |
| PG-2.9 | Automated test coverage and one-click bootstrap | Python structural/integration tests, Pester tests, Python installer manifest, runtime/dependency bootstrap and `start.bat` integration | Python suite passes in the development environment; full Pester suite and Windows runtime checks must pass on Windows. |
| PG-2.10 | Clean-machine and existing-instance acceptance | `tests/windows/Invoke-PG2Acceptance.ps1` and JSON acceptance report | Clean Windows VM, repeated provisioning, service/database health, credentials and SQLite data preservation must be verified on a disposable VM. Harness delivered; runtime run pending. |
| PG-2.11 | Documentation and final review | Windows one-click startup guide, PG-2 verification report | Installation, troubleshooting, security and rollback behaviour are documented. |

## 7. Expected outcome after PG-2

A successful PG-2 installation will provide the following. PG-2.4 and PG-2.5
now provide the Windows installation and service-management implementations,
but they remain pending Windows runtime acceptance:

1. A verified, supported PostgreSQL server installed on Windows when explicitly requested through the PG-2 provisioning mode.
2. A PostgreSQL Windows service that is detected reliably and can be started/readiness-checked safely.
3. PostgreSQL listening on loopback only, with SCRAM password authentication and no database firewall exposure.
4. A database named `xaciona` and the roles `xaciona_owner`, `xaciona_migrator` and `xaciona_app`, created or verified idempotently.
5. Credentials generated and stored securely, with no plaintext credentials committed or logged.
6. A repeatable PowerShell setup workflow orchestrated by a small `start.bat` entry point.
7. Existing PostgreSQL installations, SQLite data, uploaded files and security keys preserved.
8. Clear detection and guidance on Linux/macOS without breaking `start.sh`.
9. Automated tests and a recorded clean-Windows-install acceptance result.

### Example expected provisioning output

```text
========================================
       XACIONA POSTGRESQL SETUP
========================================
[1/8] Detecting PostgreSQL...
      Compatible installation found / not found.
[2/8] Verifying installer...
      SHA-256 and digital signature verified. (installation path only)
[3/8] Installing PostgreSQL...
      Installation completed / already installed.
[4/8] Checking PostgreSQL service...
      Service running.
[5/8] Checking database readiness...
      Connection successful on 127.0.0.1.
[6/8] Verifying XACIONA database and roles...
      Database and roles ready.
[7/8] Verifying credential storage...
      Credentials available; no secrets displayed.
[8/8] Final health check...
      PostgreSQL provisioning completed successfully.
========================================
  POSTGRESQL READY FOR XACIONA PG-3
========================================
```

The output above describes the provisioning utility, not the application database state. During PG-2, XACIONA itself continues to use SQLite. PostgreSQL becomes an application backend only after later phases deliver and verify the driver, schema and application-module compatibility.

## 8. Test and acceptance strategy

### Automated tests

- Installer manifest is pinned and malformed URLs/versions are rejected.
- SHA-256 mismatch and invalid/unknown Authenticode signer stop execution.
- Version parsing and supported-major/minor checks cover edge cases.
- Service discovery handles absent, stopped, running and multiple services.
- Port collision with a non-PostgreSQL process fails without killing that process.
- Database/role bootstrap is idempotent and preserves existing objects/passwords.
- SQL identifiers and values are passed safely; credentials never enter shell interpolation or logs.
- Credential store permissions and retrieval identity are tested.
- Setup failures leave a diagnosable state and a safe retry path.
- `start.bat` default SQLite launch path and `start.sh` remain functional.

### Manual/integration acceptance

1. Clean supported Windows VM with no PostgreSQL: run PG provisioning mode; verify download, signature/hash validation, UAC, installation, service readiness, local-only listener, database, roles and secret persistence.
2. Repeat the same command: verify no reinstall, no database recreation and no credential rotation.
3. VM with a compatible PostgreSQL already installed and running: verify it is reused without downloading.
4. VM with compatible service stopped: verify the selected service is started and checked.
5. VM with incompatible/multiple installations or occupied port: verify a safe, actionable failure with no destructive changes.
6. Tampered installer/hash or invalid signature: verify the installer is never executed.
7. Existing XACIONA SQLite installation: verify `officechat.db`, files and keys remain byte-for-byte untouched by PostgreSQL provisioning.
8. Linux/macOS: verify `start.sh` is unchanged and missing PostgreSQL results in clear setup instructions, not a failed attempt to invoke an unsupported package manager.

PG-2 is not complete until the clean-Windows VM acceptance run has been recorded. Unit tests alone are not sufficient proof that unattended installation, UAC and Windows service handling work on a real Windows host.

## 9. Rollback and recovery

- PostgreSQL provisioning must not alter the SQLite database or application data directory.
- Never run `initdb` over an existing cluster or remove an existing service/data directory automatically.
- If an XACIONA-created installation is partially provisioned, provide a diagnostic/repair path that resumes safe missing steps; do not auto-uninstall or delete cluster files.
- Keep the installer, non-secret logs and setup manifest for diagnosis; never log secret-bearing option files or credentials.
- Manual uninstall/cluster removal is a separate administrator action and is not part of `start.bat`.

## 10. Dependencies and references

- EDB installer command-line parameters (unattended mode, option file, selectable components, server port and service configuration): https://www.enterprisedb.com/docs/supported-open-source/postgresql/installing/command_line_parameters/
- PostgreSQL Windows installer page and EDB-tested Windows platform matrix: https://www.postgresql.org/download/windows/
- PostgreSQL Windows service management via `pg_ctl register`/`unregister`, and `pg_ctl` init/start/status operations: https://www.postgresql.org/docs/current/app-pg-ctl.html
- PostgreSQL version support policy and current supported minors: https://www.postgresql.org/support/versioning/

## 11. GitHub issue draft

**Title:** `[PG-2] PostgreSQL Installation and Automated Initialization`
**Priority:** Critical
**Suggested labels:** `enhancement`, `database`, `postgresql`, `migration`, `architecture`
**Milestone:** `XACIONA Database Modernization — SQLite to PostgreSQL`

The full issue body is provided in the companion file `PG-2-GitHub-Issue.md`.

---

**Planning decision:** PG-2 should deliver a secure PostgreSQL provisioning mechanism, not a premature backend switch. Keep SQLite as the active backend until PostgreSQL schema and application compatibility are completed in subsequent phases.
