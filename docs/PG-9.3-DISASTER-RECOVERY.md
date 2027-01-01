# PG-9.3 – COMPLETED: PostgreSQL Backup, Restore and Disaster-Recovery Acceptance

**Status: ACCEPTED — 28 December 2026**  
**Source:** local staging PostgreSQL database `xaciona_pg42_test`  
**PostgreSQL:** local PostgreSQL 18, loopback `127.0.0.1:5432`  
**Production:** SQLite remains the production source of truth; PG-10 cutover is not authorized.

## 1. Purpose and scope

PG-9.3 demonstrates that the staging PostgreSQL database can be backed up and restored together with its paired cryptographic keys and durable filesystem data, that the restored state passes integrity checks, and that the application-facing Psycopg pool reconnects after an operator-controlled PostgreSQL restart.

The phase is an acceptance exercise, not a production backup scheduler or high-availability implementation. PG-11 remains the separate phase for ongoing backup management, retention, scheduling, monitoring and broader recovery operations. PG-9.3 does not establish point-in-time recovery, replication, automatic failover, or production cutover readiness.

## 2. Backup and restore design

The Windows recovery runner performs the following controlled sequence:

1. Validates the accepted PG-9.2 prerequisite report for the same staging database and its source-safety/cleanup flags.
2. Reads the current source migration ledger without modifying it. The historical PG-9.1 report remains immutable point-in-time evidence and is not treated as the current staging ledger.
3. Creates a PostgreSQL custom-format backup of schema `xaciona` using `pg_dump`.
4. Copies the paired `audit.key`, `rate_limit.key`, `totp.key` and durable `files/` tree into a protected temporary work area. It does not move or rewrite source material.
5. Restores the database into a uniquely named disposable target under the intended owner/migrator setup.
6. Verifies source/restore migration-ledger identity, table counts, audit-chain integrity, cryptographic markers, TOTP decryptability, durable-data checksums and file references.
7. Requires the supplied, successful controlled-restart attestation.
8. Removes the disposable restore database and protected temporary backup/key bundle. A failed cleanup blocks acceptance.

Transient `uploads_tmp/` content is intentionally excluded because it represents incomplete upload state, not durable completed file objects. The backup/restore report is written under `%LOCALAPPDATA%\XACIONA\PG9-Reports` and must remain outside Git.

## 3. Migration-ledger reconciliation

PG-9.1's accepted cross-system report recorded version `0005` when it was generated. The PG-9.2 accepted runtime run used a staging baseline of `0001`–`0006`, then applied `0007` and `0008` only to a generated disposable runtime clone. PG-9.3 independently reads the actual source staging ledger and does not mutate it.

For this accepted run:

- Source staging applied versions: `0001`–`0006`.
- Restored database applied versions: `0001`–`0006`.
- Source and restore ledger SHA-256: `4f9d27eef161010c974aa7cef6db07344feaf3a31c56109aec3935a19f9049b6`.
- Applied-record mismatches: `0`.
- Current application registry version: `0008`.
- `0007` and `0008` remain pending on staging.

A contiguous, checksum-valid applied prefix is valid when it exactly matches the restored source ledger. Recovery acceptance must not demand that staging already has every migration registered in the current application build. Do not apply `0007` or `0008` to staging as part of this restore test, and do not edit historical acceptance reports.

## 4. Cryptographic and data integrity verification

The restore verifier checks:

- Audit-chain verification and audit-key marker continuity.
- Rate-limit key marker continuity.
- Restored `totp.key` compatibility by decrypting existing encrypted TOTP ciphertexts.
- Byte/SHA-256 equality for the paired key files and durable-data tree.
- Source/restore table row-count equality.
- Database file references, missing payload identities, size mismatches and orphaned payloads.

The accepted final run restored **34 tables**, verified the audit chain and key markers, decrypted **two TOTP ciphertexts**, and reported a matching durable-data manifest of **three entries / 108 bytes** with no mismatches.

## 5. PG-6.3 historical file-payload waiver

PG-6.3 was explicitly **waived by the operator** for transfer of five unavailable legacy file payloads. The final PG-6 verify-only report recorded five `missing_file_ids`, five source objects missing and not copied, zero source objects present but not copied, and zero source objects with size mismatches. The PG-6 acceptance record states that file metadata and message references were preserved while the unavailable legacy payload bytes were not transferred.

The repository manifest `scripts/database/pg6_waived_file_payloads.json` stores SHA-256 hashes of the five UTF-8 file IDs, not raw IDs. PG-9.3 hashes the current missing IDs and compares the exact identity set to that manifest. A count-only match is insufficient. An unknown missing ID blocks acceptance; a previously waived payload that later becomes present is allowed and is reported separately.

Accepted final-run result:

| Check | Result |
|---|---:|
| Historical waived identities | 5 |
| Current missing payload identities | 5 |
| Matched historical exclusions | 5 |
| Unclassified missing identities | 0 |
| Orphaned payloads | 0 |
| Payload size mismatches | 0 |
| Raw file IDs emitted in manifest/report | No |

Manifest SHA-256: `ccbbac46d9ebe4e167788284d989be6d7a920ae037624357cb81cb3ab335476f`.

This is identity reconciliation only. The five legacy payload bytes remain unavailable and are not claimed to have been restored. Requests for those missing legacy attachments retain the documented missing-object behavior.

Historical evidence used:

- `PG6-ACCEPTANCE-20261216-011459-071-479cf9d0.md`
- `PG6-files-polls-verify-20261216-011459-071-479cf9d0.json`

## 6. Controlled PostgreSQL restart and pool recovery

The restart drill is separate from the backup/restore runner. It holds the application-facing `xaciona_app` Psycopg pool open, captures the postmaster start time and read-only table-count snapshot, then waits for the operator to restart the local staging PostgreSQL service manually.

The utility does **not** start, stop or restart a Windows service and does not issue database writes. During the drill, other staging writers must be quiesced so row-count comparison is meaningful. Restarting the PostgreSQL Windows service affects every database on that PostgreSQL instance, not only XACIONA; the operator must verify the service is the intended local staging instance before restarting it.

The successful restart attestation verifies:

- PostgreSQL accepted connections after restart.
- `pg_postmaster_start_time()` changed.
- The existing application pool reconnected within the configured timeout.
- A read-only query succeeded after restart.
- The pre/post table-count snapshot was unchanged.
- The drill utility performed no database writes and no service restart.

Two operator-controlled drills passed. The final recovery acceptance references the latest report:

`PG93-restart-drill-20261228-110915-809-ce094c86da33.json`

## 7. Accepted live evidence — 28 December 2026

Final recovery report:

`PG93-recovery-20261228-112903-965-f1949fd1bc2d.json`

- Final status printed by the runner: **`PG-9.3 BACKUP/RESTORE AND RECOVERY ACCEPTANCE PASSED`**.
- Source database: `xaciona_pg42_test`.
- Disposable restore database: `xaciona_pg93_restore_f1949fd1bc2d_test`.
- Custom-format backup: **762,905 bytes**.
- Backup SHA-256: `b16734ce494dfa0d026874f2218ce9047f2e04bb1de695a0ca150be72eac6aff`.
- Restored tables: **34**, with no count differences.
- Source/restore migration ledger: exact match at `0006`, six applied records.
- Audit chain: `verified`.
- Cryptographic key markers: verified.
- TOTP ciphertexts decrypted: **2**.
- Durable-data copy: matching manifest, **3 entries / 108 bytes**, zero mismatches.
- PG-6 exclusions: all **5/5** missing identities matched; zero unclassified missing identities.
- Orphaned payloads: **0**; size mismatches: **0**.
- Restart report: `PG93-restart-drill-20261228-110915-809-ce094c86da33.json`, status `passed`.
- Safety: source database, source files, source key files and production SQLite were not modified; production cutover remained unauthorized.

The earlier `review_required` report (`PG93-recovery-20261228-110314-258-ac2612da37ee.json`) is superseded by the final accepted report. It correctly held acceptance pending the exact PG-6 identity manifest and restart attestation; do not treat that intermediate report as the final outcome.

## 8. Reproduction commands (Windows PowerShell)

Run from the project root with `.venv` active and the operator's existing protected credentials available. Do not paste credentials into commands or logs.

Check PostgreSQL readiness:

```powershell
& 'C:\Program Files\PostgreSQL\18\bin\pg_isready.exe' -h 127.0.0.1 -p 5432
```

Run the controlled restart drill only when it is operationally safe and other staging writers are quiesced:

```powershell
$env:PYTHONPATH = "$PWD;$PWD\src"
& ".\scripts\database\windows\PG9-Run-RestartRecoveryDrill.ps1" `
    -PostgreSQLDatabase "xaciona_pg42_test" `
    -TimeoutSeconds 180
```

After the operator has restarted the correct staging service and the drill reports `passed`, run backup/restore acceptance with its report:

```powershell
$restartReport = Join-Path $env:LOCALAPPDATA "XACIONA\PG9-Reports\PG93-restart-drill-<timestamp>-<runid>.json"
& ".\scripts\database\windows\PG9-Run-RecoveryAcceptance.ps1" `
    -PostgreSQLDatabase "xaciona_pg42_test" `
    -RestartDrillReport $restartReport
```

The commands above describe the accepted operator workflow. Do not rerun against a different database or data directory without confirming it is the matching isolated staging environment and paired keys/files.

## 9. Safety boundaries and limitations

- Source staging verification is read-only; restore writes are confined to a generated disposable database.
- Source cryptographic keys and durable files are copied, not moved or modified.
- Production SQLite was not opened or modified by PG-9.3.
- The restart utility does not restart the PostgreSQL service; the operator does so manually.
- Transient `uploads_tmp/` content is excluded.
- The five PG-6.3 waived payload bytes remain unavailable; only their identities are reconciled.
- The test proves a local staging restore and controlled connection-pool recovery, not production HA, PITR, replication or disaster recovery at another site.
- PG-11 remains responsible for ongoing PostgreSQL backup/recovery management.
- Production cutover remains unauthorized and requires the separate PG-10 decision.
