# XACIONA Database Modernization — PG-2 Progress

**Phase:** PG-2 — PostgreSQL Installation and Automated Initialization
**Priority:** Critical
**Status:** PG-2.1 through PG-2.10 implementation and test harness delivered; clean Windows runtime acceptance remains pending.
**Predecessor:** PG-1 — Database Architecture and Configuration Abstraction (`86962bf`)

## Scope boundary

PG-2 provisions PostgreSQL infrastructure but does not enable PostgreSQL as the
XACIONA application backend. SQLite remains the active backend. This phase does
not add Psycopg, PostgreSQL application schema migrations, SQLite data migration,
or the application database cutover. PG-2.8 adds an explicit, opt-in `start.bat --prepare-postgresql` provisioning mode. PG-2.9 makes ordinary Windows startup a one-click Python/dependency bootstrap followed by the SQLite-backed application. It deliberately does not install an unused PostgreSQL server until the PostgreSQL application backend becomes operational.

The current delivered work covers:

- PG-2.1: supported installer/version policy and a pinned release manifest.
- PG-2.2: read-only Windows PostgreSQL inventory and compatibility detection.
- PG-2.3: HTTPS installer acquisition with publisher sidecar, SHA-256 and
  Authenticode checks. The verified installer is cached but never executed by
  the resolver itself.
- PG-2.4: elevated, unattended EDB installation using a protected temporary
  option file, with existing-installation and port-conflict checks.
- PG-2.5: management of the exact XACIONA Windows service, managed local-only
  and SCRAM configuration, startup/restart/readiness checks, and authenticated
  verification of effective PostgreSQL settings.
- PG-2.6: idempotent creation/verification of the UTF-8 `xaciona` database,
  `xaciona` schema, and the `xaciona_owner`, `xaciona_migrator`, and
  `xaciona_app` roles, including authenticated credential/SET ROLE checks.
- PG-2.7: per-user Windows DPAPI credential storage with restricted NTFS ACLs,
  a non-secret credential index, no automatic password rotation, and redacted
  `psql` diagnostics.
- PG-2.8: explicit `start.bat --prepare-postgresql` orchestration for detection,
  installer verification/installation, service readiness, database initialization
  and credential verification. `start.sh --prepare-postgresql` reports the
  Windows-only boundary and performs guidance only.
- PG-2.9: Windows `start.bat` now uses a one-click bootstrap that checks for a
  compatible 64-bit CPython runtime, verifies/installs a pinned official Python
  installer when required, creates an isolated `.venv`, installs dependencies
  only when requirements hashes or health checks require it, and then starts
  the application. Regression checks cover the launcher and bootstrap logic.
- PG-2.10: a Windows acceptance harness verifies Python/bootstrap setup, the
  Pester and Python test suites, the normal launcher smoke path and (only when
  explicitly confirmed on a disposable VM) first/repeat PostgreSQL provisioning,
  service health, credential preservation and SQLite data preservation. The
  harness is delivered; no real Windows VM provisioning run has yet been
  completed in this development environment.

## PG-2.1 — Version, source and platform policy

### Decision

The initial approved installer is the EDB Windows x64 installer for PostgreSQL
**18.7, packaging revision 3**:

| Property | Pinned value |
|---|---|
| PostgreSQL version | `18.7` |
| EDB packaging revision | `3` |
| Platform | Windows x64 |
| Filename | `postgresql-18.7-3-windows-x64.exe` |
| Download URL | `https://get.enterprisedb.com/postgresql/postgresql-18.7-3-windows-x64.exe` |
| SHA-256 | `9ee23b8c189ea41d04c7b65d71cdaead1ed09255ebf038cc6b36e0d1d40b5980` |
| Checksum URL | Installer URL with `.sha256` appended |
| Expected Authenticode signer | Subject contains `EnterpriseDB Corporation` |

The pinned metadata lives in
`scripts/database/common/installer-manifest.json`. The checksum was taken from
the publisher-hosted EDB `.sha256` sidecar for this exact installer. The
manifest pins the hash rather than trusting a checksum fetched at runtime; the
runtime sidecar is an additional drift check and must match the checked-in pin.

### Why PostgreSQL 18.7 rather than 19.0?

PostgreSQL 19.0 was released on November 19, 2026, and is the current upstream
major release. However, the PostgreSQL community's Windows installer page
currently identifies EDB-tested Windows platforms for PostgreSQL 18 and earlier
and does not list a tested Windows platform row for PostgreSQL 19. The EDB
installer download page exposes the PostgreSQL 18.7 Windows artifact and its
checksum sidecar. For an unattended Windows installer we should prefer a
supported, verifiable installer over selecting the newest upstream major
without a published EDB Windows compatibility entry.

PostgreSQL 18.7 remains in upstream support. Re-evaluate PostgreSQL 19 only
when EDB publishes a corresponding Windows installer and supported-platform
information, and after XACIONA runs the complete clean-machine acceptance
matrix against it. No automatic major-version upgrade is allowed.

### Initial OS matrix

- Windows 11 x64 desktop, relying on EDB's statement that its tested Windows
  Server platforms can generally be expected to work on comparable desktop
  releases.
- Windows Server 2025 x64.
- Windows Server 2022 x64.

This phase does not claim support for Windows on ARM, 32-bit Windows, Windows 10,
or Windows Server versions older than 2022. The matrix is deliberately
conservative and must be confirmed with a clean Windows VM before PG-2 closes.

### Installation components (policy for PG-2.4)

The unattended installer enables only the PostgreSQL server and command-line
tools. pgAdmin and StackBuilder are not prerequisites for the XACIONA server
runtime and remain disabled unless a later product requirement explicitly adds
them.

## PG-2.2 — PostgreSQL detection

Implementation:

- `scripts/database/windows/detect-postgresql.ps1`
- `scripts/database/windows/Xaciona.PostgreSQLProvisioning.psm1`

The detector is read-only. It checks PostgreSQL installation registry entries,
Windows service command lines, standard EDB installation directories and the
current executable search path. It records the executable and data paths,
version metadata, service name/state, configured port and loopback TCP listener status.

The detector selects no installation when more than one candidate is found.
Multiple clusters using one PostgreSQL `bin` directory are distinct candidates,
keyed by their service/data directory rather than collapsed into one entry. It
does not execute discovered PostgreSQL binaries, stop/start services, alter
`postgresql.conf`, register services, create databases, delete files or trigger
an upgrade. It checks TCP listener presence only; it does not claim the server
has accepted an authenticated database connection. The next phase will run
readiness checks from the verified installation. It also enforces the initial
Windows host policy (Windows 11 x64, Server 2022 x64, or Server 2025 x64)
and rejects Windows 10 and ARM64 hosts.

Statuses:

- `NotInstalled`
- `Compatible`
- `Incompatible`
- `Ambiguous`
- `PortConflict`
- `ServiceNotRegistered`
- `NotReady`
- `IncompleteInstallation`
- `ListenerOwnerUnknown`
- `ServiceTransition`

A compatible candidate must be PostgreSQL major 18 at version 18.7 or newer,
have a data directory, have `pg_ctl.exe`, and have exactly one unambiguous
Windows service. A stopped service can be selected for a later service-start
step; a running service must have a matching loopback TCP listener before it is
marked reusable. This is an inventory-level signal only, not an authenticated
database health check.

The port parser reads `postgresql.conf` and then
`postgresql.auto.conf` (so an auto-conf override wins). It does not expand
`include`/`include_dir` directives or resolve environment substitutions. The
reported port is therefore a best-effort inventory value, not a substitute for
the authoritative `SHOW port` query planned for the later connectivity phase.

Example command (Windows PowerShell 5.1 or PowerShell 7):

```powershell
.\scripts\database\windows\detect-postgresql.ps1 -AsJson
```

## PG-2.3 — Secure installer acquisition

Implementation:

- `scripts/database/windows/resolve-installer.ps1`
- `scripts/database/windows/Xaciona.PostgreSQLProvisioning.psm1`
- `tools/database_provisioning/manifest.py`
- `tests/database_provisioning/test_installer_manifest.py`

Acquisition sequence:

1. Validate the checked-in manifest: schema, exact filename/version/revision,
   HTTPS host/path, pinned SHA-256, file-size ceiling and required signer.
2. Fetch the publisher's checksum sidecar over HTTPS from
   `get.enterprisedb.com` and require it to match the checked-in SHA-256.
3. Create a cache directory under `%LOCALAPPDATA%\XACIONA\InstallerCache`
   with ACLs restricted to the current Windows user and SYSTEM. Reparse-point cache directories are rejected.
4. Download to a unique partial filename, refusing HTTP redirects so only the pinned canonical EDB URL is accepted.
5. Enforce the configured maximum download size.
6. Verify the actual file SHA-256 against the pinned manifest.
7. Verify Windows Authenticode status is `Valid` and the signer certificate
   simple name equals `EnterpriseDB Corporation`.
8. Atomically move the verified artifact into the private cache.
9. Return the verified file path and metadata. Do not execute the installer.

A cached installer is rechecked before reuse. A missing or changed publisher
sidecar, a checksum mismatch, an invalid Authenticode status, an unexpected
signer, an out-of-policy URL, HTTP redirect or download error causes a fail-closed error.

Example command (Windows PowerShell 5.1 or PowerShell 7):

```powershell
.\scripts\database\windows\resolve-installer.ps1 -AsJson
```

## PG-2.4 — Automated PostgreSQL installation

Implementation:

- `scripts/database/windows/install-postgresql.ps1`
- `scripts/database/windows/Xaciona.PostgreSQLProvisioning.psm1`

The installer revalidates the checked-in manifest, pinned SHA-256 and exact
EnterpriseDB Authenticode signer immediately before execution. It invokes the
read-only detector. A fresh installation proceeds only if its state is
`NotInstalled` with no candidates. A compatible instance can be reused only
when service name, binary path, data path and port match the exact XACIONA
configuration and it passes authenticated PG-2.5 readiness. Unfamiliar,
ambiguous, incompatible and incomplete installations are not automatically
adopted, upgraded or overwritten. It verifies the requested
TCP port is not already listening and never stops another process to free it.

For the actual system install, the script requests UAC elevation. It selects
the EDB unattended option-file mechanism rather than putting the superuser or
Windows service-account passwords in process arguments. The temporary option
file is created under a protected ProgramData staging directory with an ACL
restricted to the installing user and SYSTEM, then deleted after the installer
returns. The installer enables only `server` and `commandlinetools`; pgAdmin
and StackBuilder are omitted.

The current canonical defaults (superseding the original PG-2 ProgramData data-directory proposal) are:

| Setting | Value |
|---|---|
| Installation directory | `%ProgramFiles%\PostgreSQL\18` |
| Data directory | `%ProgramFiles%\PostgreSQL\18\data` |
| Windows service | `XacionaPostgreSQL18` |
| Windows service account | `xaciona_pgsvc18` |
| PostgreSQL bootstrap superuser | `postgres` |
| Listener port | `5432` |

A cryptographically random PostgreSQL bootstrap superuser password is protected
using Windows DPAPI and stored at
`%LOCALAPPDATA%\XACIONA\Secrets\postgresql-superuser-bootstrap.dpapi`.
This temporary bootstrap secret is bound to the Windows user profile that
performs the elevated installation. The UAC relaunch carries the original user SID
and rejects elevation under a different administrator account, preventing the
DPAPI secret from being written to an inaccessible alternate profile. PG-2.7 extends this store with separate application and migration credentials
and documents its CurrentUser identity boundary. The independent Windows
service-account password is not persisted by XACIONA; the Windows service
manager retains the service logon configuration.

After EDB reports success, the script validates the registered service's
`pg_ctl.exe` path, service name, data directory, cluster `PG_VERSION` and
installed binary version. It then invokes PG-2.5 hardening/readiness before it
reports a fresh install as complete. It does not change the XACIONA application
backend or the existing SQLite data.

## PG-2.5 — PostgreSQL Windows service management

Implementation:

- `scripts/database/windows/ensure-postgresql-service.ps1`
- `Get-XacionaPostgreSQLServiceCommandDetails` in the shared provisioning module

The manager acts only on the explicitly named XACIONA service and verifies the
service command line resolves to the expected `pg_ctl.exe`, PostgreSQL
installation directory and XACIONA data directory. It also verifies the
cluster's major version, installed server binary policy and dedicated Windows
service account. It supports `EnsureRunning`, `Start`, `Stop`, `Restart` and
read-only `Status` actions. `EnsureRunning` sets the service startup mode to
Automatic, handles normal service transition states and waits for service
readiness.

For the XACIONA-managed cluster it maintains clearly marked, idempotent
configuration blocks:

- `postgresql.conf`: `listen_addresses = '127.0.0.1'`,
  `password_encryption = 'scram-sha-256'`, and the selected listener port.
- `pg_hba.conf`: a first-match loopback host rule requiring
  `scram-sha-256` from `127.0.0.1/32`.

Original configuration files are backed up once using the suffix
`.xaciona-pg25.bak`; later runs replace only the managed marker block. A
conflicting setting in `postgresql.auto.conf` stops the operation instead of
silently overriding an `ALTER SYSTEM` choice. On Windows, PostgreSQL documents
that changes to `pg_hba.conf` are applied immediately to subsequent connections;
the service manager restarts the server when the main configuration changes.

After startup, the manager waits for `pg_isready`, then runs an authenticated
`psql` query to verify the effective listen address, password-encryption mode
and port. The bootstrap credential is decrypted using the current Windows
user's DPAPI profile and is supplied to `psql` only through its child-process
environment, not command-line arguments or output. Service management must
therefore be run under the same Windows user profile that performed PG-2.4.

The service manager deliberately does not register, upgrade, uninstall or
reinitialize services/clusters. If the expected service is absent or points to
any other binary/data path/account, it fails closed without touching the
unrelated installation.

## PG-2.6 — Database and user initialization

Implementation:

- `scripts/database/windows/initialize-xaciona-database.ps1`
- `scripts/database/windows/Xaciona.PostgreSQLCredentials.psm1`

The initializer first requires PG-2.5 `Status` to return `Ready` for the exact
XACIONA service, configured paths and port. It also verifies PostgreSQL 18's
cluster marker and `psql.exe`, then takes an exclusive per-user initialization
lock. It authenticates to the cluster through loopback as the bootstrap
`postgres` role and reads the existing XACIONA role/database state before
creating anything.

It creates only missing objects. Existing role attributes, database owner,
database encoding, schema owner and role membership options are checked before
reuse. An unexpected owner, incompatible role attribute, existing membership
with excessive `ADMIN`/`INHERIT`/`SET` rights, or missing protected credential
causes a fail-closed error. It does not drop databases/roles, reinitialize a
cluster, alter role passwords, or automatically adopt an unrelated database.

The role model is:

| Role | Login | Policy |
|---|---:|---|
| `xaciona_owner` | No | Database and `xaciona` schema owner; no elevated cluster attributes. |
| `xaciona_migrator` | Yes | `NOINHERIT`; may explicitly `SET ROLE xaciona_owner`; no superuser/database/role creation, replication or RLS-bypass rights. |
| `xaciona_app` | Yes | Same restricted login attributes; receives database `CONNECT` only at the PG-2.6 baseline (no `TEMPORARY` or schema rights). |

The database uses UTF-8 and is owned by `xaciona_owner`; the application schema
is named `xaciona` and has the same owner. Public database connect/temporary
and public schema privileges are revoked. The initializer confirms that both
login credentials authenticate, that the migrator can `SET ROLE` to the owner,
and that the app role has database connect. The PG-2.6 baseline checks that no
schema rights were accidentally inherited by the app role; later intentional
schema grants are retained by reruns rather than revoked.

Passwords are supplied to `psql` by the child-process `PGPASSWORD` environment
for authentication and by redirected standard input for role-creation SQL;
there is no plaintext SQL file or secret-bearing command-line argument. Error
diagnostics redact all known credential strings.

## PG-2.7 — Credential generation and secure storage

Implementation:

- `scripts/database/windows/Xaciona.PostgreSQLCredentials.psm1`
- `%LOCALAPPDATA%\\XACIONA\\Secrets\\postgresql-credential-index.json`
- `postgresql-xaciona-app.dpapi`
- `postgresql-xaciona-migrator.dpapi`

The existing PG-2.4 `postgres` bootstrap credential remains at
`postgresql-superuser-bootstrap.dpapi`. PG-2.7 adds independent, high-entropy
application and migrator passwords. Each is serialized as a `SecureString`
using Windows DPAPI **CurrentUser** scope. The per-user secrets directory and
individual secret files receive explicit NTFS ACLs for the provisioning user
and SYSTEM. The JSON index contains role names, purpose, provider/scope and
filenames only; it does not contain credentials.

Secret files are persisted before role creation. If setup is interrupted after
persistence, a retry reuses the same secret. Existing files are never silently
replaced or rotated; if a database login already exists but its credential file
is missing or cannot be decrypted for the current user, initialization stops
and requires an explicit recovery process. The initializer does not output
secret values and clears its references/secure-string instances on exit.

**Identity boundary:** this first provider is intentionally DPAPI CurrentUser,
not machine-wide. Provisioning and future runtime retrieval must occur under
the same Windows user profile. A separately installed Windows service running
under another identity cannot decrypt these files. PG-2.8/runtime integration
must either run the application under the provisioning identity or provide a
separately reviewed and tested credential handoff. No password-export command
is included.

PostgreSQL 18 role membership semantics support the explicit membership
options used here: `INHERIT FALSE` denies automatic privilege inheritance while
`SET TRUE` permits the migration identity to explicitly assume the owner role.
See PostgreSQL's official [GRANT role membership documentation](https://www.postgresql.org/docs/18/sql-grant.html)
and [role membership documentation](https://www.postgresql.org/docs/18/role-membership.html).

## Automated validation performed

Python provisioning and database tests (including PG-2.8 launcher integration checks):

```text
122 passed
```

They cover manifest integrity, approved URL/port constraints, exact package
revision, version compatibility, checksum parsing and structural safety checks
for the installer and service scripts. These remain Python/static checks, not
execution of the PowerShell code on Windows. Structural tests do not execute the
PowerShell code or prove Windows runtime behaviour. Launcher details are documented
in `docs/architecture/database-modernization-phase-2-8-launcher-integration.md`.

PowerShell Pester tests were added/extended at
`tests/database_provisioning/powershell/Provisioning.Common.Tests.ps1`, but they
were **not executed** in this development environment because neither
`powershell.exe` nor `pwsh` is installed here. The detector, downloader, UAC
flow, EDB installer and Windows service operations require a Windows runtime
for end-to-end validation. No claim is made that PostgreSQL was installed or
that Authenticode was executed on a Windows host during this work.

## Remaining work in PG-2

- PG-2.4: delivered; Windows UAC/unattended installation acceptance pending.
- PG-2.5: delivered; Windows service/configuration/readiness acceptance pending.
- PG-2.6: implemented; real Windows/PostgreSQL integration acceptance pending.
- PG-2.7: implemented; same-user DPAPI acceptance and runtime identity handoff pending.
- PG-2.8: launcher integration delivered; Windows runtime acceptance pending.
- PG-2.9: full automated tests and documentation.
- PG-2.10: clean Windows VM acceptance on a clean host and with an existing
  compatible/incompatible/multiple PostgreSQL installation.

PG-2 is not complete until the real Windows acceptance matrix passes and the
existing SQLite data and security material are confirmed untouched.

## References

- [PostgreSQL versioning policy](https://www.postgresql.org/support/versioning/)
- [PostgreSQL Windows installers and EDB-tested platform matrix](https://www.postgresql.org/download/windows/)
- [EDB PostgreSQL installer download/checksum page](https://www.enterprisedb.com/downloads/postgres-postgresql-downloads)
- [Pinned EDB PostgreSQL 18.7-3 installer SHA-256 sidecar](https://get.enterprisedb.com/postgresql/postgresql-18.7-3-windows-x64.exe.sha256)
- [EDB Windows installer command-line parameters](https://www.enterprisedb.com/docs/supported-open-source/postgresql/installing/command_line_parameters/)
- [EDB Windows installation requirements](https://www.enterprisedb.com/docs/supported-open-source/postgresql/installing/requirements/)
- [EDB installer signing update (EnterpriseDB/edb-installers issue #713)](https://github.com/EnterpriseDB/edb-installers/issues/713)
