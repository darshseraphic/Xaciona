# PG-9.4 DR-08 WinSock pending-connect fix

## Root cause

On Windows, a non-blocking TCP `connect_ex()` can first return WinSock error
`10035` (`WSAEWOULDBLOCK`). This means the connection attempt is pending; it
is not the final result. The former DR-08 probe treated that intermediate code
as proof that the closed loopback port had not refused the connection.

The corrected probe waits for socket completion with `select.select()` and
then reads `SO_ERROR`. For a closed loopback port, the final result should be
`10061` (`WSAECONNREFUSED`). POSIX `ECONNREFUSED` is also supported.

## Apply

Extract the package into the repository root, then run from that root:

```powershell
.\.venv\Scripts\python.exe scripts\database\patch_pg94_dr08_winsock.py
```

The patcher:

- Requires exactly one match for the previous DR-08 implementation.
- Creates a timestamped backup beside the target Python file.
- Changes only `scripts/database/pg94_operational_acceptance.py`.
- Does not connect to PostgreSQL or alter Windows configuration.

If the script reports zero or multiple matches, it makes no changes. Do not
force the patch; inspect the current implementation first.

## Verify

Run the focused regression first:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\database\test_pg94_operational_acceptance.py -q
```

Then the full repository suite:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Expected focused result: `39 passed` (subject to any other local test changes).
Expected full-suite result: all collected tests pass; the previous baseline was
`936 passed, 6 skipped` with the DR-08 regression failing.

Only after both suites pass should the live bulk acceptance be rerun:

```powershell
.\scripts\database\windows\Invoke-PG94BulkAcceptance.ps1
```

A passing mocked DR-08 regression proves the collector correctly observes a
closed loopback TCP endpoint and then verifies a fresh read-only staging
`SELECT 1`. It does not itself constitute the live recovery drill; that still
requires the OA-5 run against the configured staging target.
