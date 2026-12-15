# PG-4.2 CLI import-path hotfix

## Symptom

Running `scripts/database/pg4_migrate_accounts.py` by absolute path from the
Windows PowerShell runner failed with:

```text
ModuleNotFoundError: No module named 'tools'
```

## Cause

When Python executes a file by path, it puts the script's directory
(`scripts/database`) at `sys.path[0]`. The repository root is not guaranteed to
be on the import path. The CLI imported `tools.database_migration` before
adding the repository root.

## Fix

The CLI now resolves the repository root from its own location and inserts it
at the front of `sys.path` before importing project modules. It therefore
works whether launched from the repository root, another working directory,
or the PowerShell wrapper.

No database, migration, credential, Redis, or application behavior is changed.
The hotfix does not execute a migration; rerun the PG-4.2 command in its
(default) dry-run mode after applying it.

## Apply

Extract the hotfix ZIP into the XACIONA repository root and overwrite:

`scripts/database/pg4_migrate_accounts.py`

The existing `tools/__init__.py` and `tools/database_migration/__init__.py`
from the PG-4.1 migration package should remain present. This patch does not
replace them.

## Verify

From the repository root:

```powershell
python -m py_compile .\scripts\database\pg4_migrate_accounts.py
```

Then rerun the existing Windows PG-4.2 runner without `-Apply` or
`-VerifyOnly` to perform the dry-run:

```powershell
.\scripts\database\windows\PG4-Run-UserCredentialMigration.ps1 `
    -PreflightReport "$env:LOCALAPPDATA\XACIONA\PG41-Preflight\PG41-preflight-20261215-172809-711-82a5b672.json"
```

The runner must report `ready_for_apply` before any import is considered.
