# XACIONA PG-2.9 / PG-2.10 — One-click startup and acceptance

**Phase:** PG-2 — PostgreSQL Installation and Automated Initialization  
**Subphases:** PG-2.9 Automated Testing and Regression Verification; PG-2.10 Clean-machine and existing-instance acceptance  
**Status:** Implementation and acceptance harness delivered. Windows runtime acceptance remains pending.  
**Platform:** Windows 11 x64 / supported Windows Server x64

## 1. User-facing design

The normal Windows user starts XACIONA by double-clicking:

```bat
start.bat
```

The launcher runs the Windows bootstrap before launching the application:

```text
start.bat
  |
  v
scripts/bootstrap/windows/bootstrap-xaciona.ps1
  |
  +--> ensure-python.ps1
  |      +--> reuse compatible CPython 3.10–3.14 x64, or
  |      +--> download the pinned CPython 3.14.11 x64 installer
  |      +--> verify SHA-256 and Authenticode publisher
  |      +--> install per-user, without changing machine PATH
  |
  +--> create/reuse the project .venv
  +--> install requirements.txt only when hash/health checks require it
  +--> verify imports and pip dependency consistency
  +--> validate the currently supported application backend
  |
  v
.venv/Scripts/python.exe run.py --https
```

The first launch requires Internet access if Python or application packages are
missing. Later launches reuse the runtime and virtual environment. Package
installation is skipped when the requirements hash, Python minor version and
runtime health checks match the successful setup marker.

The setup marker is stored inside `.venv` as `.xaciona-dependencies.json`. It
contains only a requirements hash, Python minor version, completion timestamp
and development/runtime flag. It contains no credentials or secret values.

## 2. Python runtime policy

The bootstrap accepts 64-bit CPython 3.10 through 3.14. It searches the Python
launcher and regular `python.exe` commands for a compatible interpreter. It
ignores Windows Store execution aliases. If no compatible runtime is found, it
uses the checked-in manifest:

` scripts/bootstrap/common/python-installer-manifest.json `

The currently pinned artifact is CPython 3.14.11 x64 from the official
`python.org` download endpoint. Before execution, the bootstrap checks:

1. The exact manifest version, filename and HTTPS URL.
2. The manifest SHA-256 against the reviewed constant in the PowerShell module.
3. The downloaded file's SHA-256.
4. Windows Authenticode status `Valid` and the expected Python Software
   Foundation signer.
5. The installed executable's version, implementation and 64-bit architecture.

The installer runs per-user under `%LOCALAPPDATA%\XACIONA\Runtime\Python`.
Its diagnostic log is stored at
`%LOCALAPPDATA%\XACIONA\Logs\python-3.14.11-install.log`. It does not edit
the machine or user `PATH`, install a global launcher, or request administrator access. A failed or unexpected existing managed-runtime
directory is not overwritten automatically.

## 3. Virtual environment and package behaviour

The project virtual environment is `.venv`. The bootstrap:

- Reuses it if its interpreter is a supported 64-bit CPython runtime.
- Preserves an incompatible existing `.venv` by moving it into
  `%LOCALAPPDATA%\XACIONA\Backups` before creating a replacement.
- Hashes `requirements.txt` (and `requirements-dev.txt` for the acceptance
  harness).
- Runs a package import probe and `pip check` before deciding dependencies are
  healthy.
- Installs packages only if the marker is missing/stale or the health check
  fails.
- Writes the dependency marker only after installation and verification both
  succeed.

If package installation fails, the bootstrap exits non-zero and does not write
an up-to-date marker. The user can correct the network/package issue and rerun
`start.bat`.

## 4. PostgreSQL installation boundary

PG-2 has implemented PostgreSQL provisioning, but the application still uses
SQLite. The PG-1 database manager does not yet provide PostgreSQL connectivity,
and PG-3/subsequent phases still need to add the PostgreSQL schema and module
compatibility. Therefore, normal `start.bat` startup deliberately does **not**
install PostgreSQL as an unused service.

For PG-2 integration testing or an administrator-prepared host, the same public
batch file offers:

```bat
start.bat --prepare-postgresql
```

This calls `scripts/database/windows/ensure-postgresql.ps1`, which can request
UAC and provision PostgreSQL. It does not switch the application's active
backend, migrate SQLite data, or automatically install PostgreSQL on ordinary
application startup. Once a later phase makes PostgreSQL the accepted active
backend, normal startup can conditionally invoke this provisioning workflow
when PostgreSQL is selected/required.

Selecting `XACIONA_DB_BACKEND=postgresql` in this PG-2 build is rejected with a
clear error rather than silently falling back to SQLite.

## 5. PG-2.9 automated test coverage

The delivered test coverage includes:

- Python manifest, URL, SHA pin and publisher policy checks.
- Python-version parsing and supported-version policy tests.
- Hash/signature validation path checks.
- Windows Store alias and reparse-point safety checks.
- `.venv`, dependency-marker and package-health behaviour checks.
- `start.bat` orchestration order and PostgreSQL deferral checks.
- Linux/macOS launcher compatibility checks.
- Pester tests for the bootstrap helper module and pinned manifest.
- PowerShell parser validation across bootstrap scripts, database scripts and
'tests/windows/Invoke-PG2Acceptance.ps1`.

From the project root, run the focused Python suite:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\database tests\database_provisioning -q
```

Run all Pester provisioning tests using Pester 5 or later (Pester 6.3.0 is also
supported):

```powershell
Invoke-Pester -Path ".\tests\database_provisioning\powershell" -PassThru
```

Pester is a developer/test tool only. It is not installed by `start.bat` and is
not required by XACIONA end users.

## 6. PG-2.10 acceptance harness

The Windows acceptance script is:

`tests/windows/Invoke-PG2Acceptance.ps1`

Run it from the repository root in a supported Windows x64 PowerShell session:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
.\tests\windows\Invoke-PG2Acceptance.ps1
```

The non-provisioning run:

1. Validates supported Windows x64 host policy.
2. Bootstraps the Python runtime and runtime/development requirements.
3. Runs the full PG-2 Pester provisioning test directory.
4. Runs focused Python database/provisioning tests.
5. Runs `start.bat --help` as a non-persistent normal-startup smoke test.
6. Records PostgreSQL detection state.
7. Writes a JSON report under `tests/windows/reports/`.

The report status `AutomatedTestsPassed_RuntimeAcceptancePending` is expected
when PostgreSQL installation has not been run. It must not be interpreted as a
complete PG-2.10 platform acceptance.

### Clean-VM provisioning run

The following command can install a Windows PostgreSQL service. Run it **only
on a disposable Windows VM** or another machine explicitly approved for the
installation test:

```powershell
.\tests\windows\Invoke-PG2Acceptance.ps1 -ProvisionPostgreSQL -Confirm
```

The script asks for explicit `ShouldProcess` confirmation before provisioning.
It snapshots the XACIONA `data/` directory, runs the same
`start.bat --prepare-postgresql` entry point, verifies PostgreSQL service
readiness and database initialization, repeats provisioning, and compares
DPAPI credential artifacts and the XACIONA data snapshot. It records results
in a JSON report. UAC can appear for the PostgreSQL service installation; use
the same Windows account that started the test because PG-2.7 stores secrets
using DPAPI CurrentUser scope.

### Additional acceptance scenarios

The clean-VM acceptance should be complemented with these controlled scenarios
on disposable VMs or snapshots:

| Scenario | Procedure | Expected outcome |
|---|---|---|
| Fresh host | No PostgreSQL installed; run the provisioning acceptance | Installer verified, installed, service ready, database/roles created |
| Repeat run | Run `start.bat --prepare-postgresql` again | Existing XACIONA installation reused; no reinstall or credential rotation |
| Existing exact XACIONA instance | Restore a VM snapshot after a successful provision, then rerun | Instance reused without downloading/running the installer again |
| Stopped XACIONA service | Stop only the XACIONA-managed service, then rerun provisioning | That service starts and passes authenticated readiness |
| Unrelated PostgreSQL | Have an unrelated cluster/service installed | Provisioner refuses automatic adoption; unrelated service/data remains unchanged |
| Port conflict | Occupy the configured port with a non-PostgreSQL process | Provisioner reports conflict and does not terminate the process |
| Invalid installer | Alter the cached installer or test manifest in an isolated test copy | Hash/signature/manifest gate blocks execution |
| SQLite preservation | Populate `data/` with representative test data before provisioning | Files and keys remain byte-for-byte unchanged |

Do not run all scenarios by manually changing a real production service or
cluster. Restore VM snapshots between cases.

## 7. Acceptance status and limitations

Implementation and automated test harness delivery do not prove that Windows
runtime operations have succeeded. This development environment is Linux and
has no Windows PowerShell, Windows UAC, Authenticode trust store, Windows
Installer service, DPAPI or PostgreSQL Windows service. The clean Windows VM
acceptance must therefore be executed externally and its JSON report retained
with the release evidence.

The PG-2.10 harness verifies the real Windows path when run as documented; it
is not represented as already executed in this development environment.

## 8. References

- CPython 3.14.11 release: <https://www.python.org/downloads/release/python-31411/>
- Python Windows install documentation: <https://docs.python.org/3/using/windows.html>
- Pester 6 `Invoke-Pester` and result object: <https://pester.dev/docs/commands/invoke-pester> and <https://pester.dev/docs/usage/result-object>
