# PG-9.4 OA-1 — Windows identity, DPAPI and ACL inspection

## Purpose

`Invoke-PG94OA1-ReadOnly.ps1` collects first-pass evidence for the PG-9.4 OA-1 gate:

- The Windows identity and host context used to run the inspection.
- The XACIONA PostgreSQL Windows service identity and its configured data directory.
- Whether existing XACIONA PostgreSQL DPAPI credential blobs decrypt under the invoking Windows user, without exposing plaintext.
- Whether the DPAPI secrets directory, credential files and credential index have the private current-user + SYSTEM DACL policy documented by the provisioning module.
- NTFS ACL snapshots for the PostgreSQL data directory and discovered application data directories.

The implementation follows the XACIONA provisioning contract documented in `scripts/database/README.md`: service `XacionaPostgreSQL18`, service account `xaciona_pgsvc18`, per-user secrets under `%LOCALAPPDATA%\XACIONA\Secrets`, DPAPI `CurrentUser`, and the three documented `.dpapi` files.

## Run from the project root

Open 64-bit Windows PowerShell 5.1 or PowerShell 7. From the XACIONA repository root:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
.\scripts\database\windows\Invoke-PG94OA1-ReadOnly.ps1
```

No administrator elevation is required to attempt the inventory. An elevated run may expose more service/ACL metadata, but the report records whether the process was elevated. Do not switch Windows accounts merely to make the checks pass: CurrentUser DPAPI data belongs to the profile that created it.

Optional explicit paths:

```powershell
.\scripts\database\windows\Invoke-PG94OA1-ReadOnly.ps1 `
  -ProjectRoot (Get-Location).Path `
  -OutputDirectory "$env:LOCALAPPDATA\XACIONA\PG94-Reports\OA1"
```

## Output

The only writes made by this collector are two timestamped evidence files in the selected output directory:

- `PG94-OA1-<timestamp>.json` — machine-readable evidence.
- `PG94-OA1-<timestamp>.md` — operator-readable summary.

Default output directory:

`%LOCALAPPDATA%\XACIONA\PG94-Reports\OA1`

Keep these reports local. They include Windows account names, SIDs, service names and filesystem paths. They deliberately exclude credential plaintext and raw service command lines.

## Status meanings

- `PASS`: the specific check met the documented assertion.
- `FAIL`: the observed evidence contradicts a security assertion, such as a DPAPI decryption failure or unexpected allow ACE on the private secrets DACL.
- `REVIEW_REQUIRED`: evidence was collected but requires human interpretation; data-directory ACL snapshots fall into this category because effective access also depends on group membership and token privileges.
- `BLOCKED`: required evidence was unavailable. Missing services/credentials are not treated as successful.
- Overall `INCOMPLETE`: there are blocked or review-required checks and no hard failure.

## Important DPAPI distinction

The documented credential format is DPAPI `CurrentUser`. A successful check proves that the *invoking Windows user* can decrypt the existing blob. It does not prove that the PostgreSQL service account `xaciona_pgsvc18`, or a future application service identity, can decrypt it. The project documentation has described the DPAPI-to-Python/runtime credential-provider handoff as a separate integration task. OA-1 must not claim that identity handoff is accepted merely because this collector succeeds.

## Read-only guarantees

The collector does not:

- Start, stop, restart, install or reconfigure Windows services.
- Create, rotate, overwrite, or delete credentials.
- Decrypt secrets into plaintext or print secret material.
- Change NTFS permissions or ownership.
- Connect to PostgreSQL or run SQL.
- Migrate, create, alter, restore, or delete databases.
- Change `DATABASE_BACKEND` / `XACIONA_DB_BACKEND`, or switch production away from SQLite.

It does create the evidence output directory when needed and writes its JSON/Markdown reports there. It does not write into the project tree unless the operator explicitly chooses an output directory inside it.

## Current limitations

1. Data-directory ACL collection is an ACL snapshot, not a full Windows effective-access simulation.
2. Application data path discovery uses the current PowerShell process environment and the project-local `data` default. It may not reflect a separately launched app process's environment.
3. It inventories known provisioning secrets only. It does not search the whole disk for additional secret files.
4. OA-1 is not complete until the generated report is reviewed, all mandatory findings are closed, and the exact Windows host context is documented.
