# PG-9.2 / PG-9.3 Implementation Notes

**Last updated:** 28 December 2026 (Asia/Kolkata)  
**Current status:** PG-9.2 and PG-9.3 accepted on isolated PostgreSQL staging/disposable targets.

These notes summarize the accepted implementation and operator evidence. Per-run JSON reports remain under `%LOCALAPPDATA%\XACIONA\PG9-Reports`; they contain machine-specific evidence and must not be committed.

## PG-9.2 — application runtime acceptance

The runtime runner clones the `xaciona` schema and migration ledger from staging into a generated disposable PostgreSQL database. It applies pending PG-9.2 migrations as `xaciona_migrator`, then executes application runtime tests as `xaciona_app`.

- Staging source: `xaciona_pg42_test`, read-only baseline at `0001`–`0006` for the accepted run.
- Disposable runtime target: `xaciona_pg92_runtime_c0ea858d9c84_test`.
- Migrations `0007` (`pg92_scoped_member_security_operations`) and `0008` (`pg92_scoped_member_account_cleanup`) were applied transactionally to the disposable clone only.
- The final clone ledger was `0001`–`0008`, with no pending migrations.
- Runtime role: `xaciona_app`.
- Result: **22 passed, 0 failed, 0 errors, 0 skipped; zero known runtime gaps.**
- Evidence: `PG92-runtime-20261228-095331-209-c0ea858d9c84.json`.

Migration/function summary:

| Version | Scope |
|---|---|
| `0005` | Scoped administrator operations, including `pg9_admin_delete_account(...)` |
| `0006` | Scoped administrator deletion cleanup and registration-request cleanup |
| `0007` | Scoped member password/TOTP/security/tombstone operations |
| `0008` | `pg9_member_delete_account(...)` for atomic tombstone and dependent account cleanup |

The accepted runtime suite verified administrator create/update/password reset/delete operations, registration-request cleanup, restricted app-role privileges, member password/TOTP operations, and member self-deletion including dependent-row cleanup. It did not grant broad table DML rights to `xaciona_app`.

The accepted report recorded source staging and production SQLite unchanged, disposable-only writes, cleanup success and production cutover unauthorized. Do not apply `0007` or `0008` to staging as part of the PG-9.2 runtime test.

## PG-9.3 — backup, restore and disaster recovery

The recovery runner performs a PostgreSQL custom-format backup of schema `xaciona`, copies the matching `audit.key`, `rate_limit.key`, `totp.key` and durable `files/` data into a protected temporary bundle, restores the backup into a uniquely named disposable PostgreSQL database, and runs integrity checks. Transient `uploads_tmp/` is intentionally excluded.

### Migration-ledger reconciliation

PG-9.1's historical report recorded `0005`; PG-9.2 used a staging baseline through `0006`, and `0007`/`0008` were applied only to its disposable runtime clone. PG-9.3 reads the current source and restored ledgers in read-only transactions and verifies a contiguous, checksum-valid applied prefix plus exact source/restore equality. It does not require staging to be at the latest migration known to the current code registry.

Accepted PG-9.3 source and restore ledgers both contained `0001`–`0006`, with ledger SHA-256 `4f9d27eef161010c974aa7cef6db07344feaf3a31c56109aec3935a19f9049b6`. Versions `0007` and `0008` remained pending on staging. No migration was applied to staging by the recovery acceptance.

### PG-6.3 historical payload waiver

PG-6.3 was waived by the operator for five unavailable historical payload transfers. The final PG-6 verify-only report preserves five metadata rows and message references while recording five source payloads missing and not copied. The repository manifest `scripts/database/pg6_waived_file_payloads.json` stores SHA-256 hashes of the five file IDs, not raw IDs or payload contents.

The accepted PG-9.3 run matched all five current missing file identities to the manifest: five matched, zero unclassified, zero orphaned payloads, zero size mismatches. This recognizes the documented historical exclusion; it does not recover the unavailable bytes.

### Accepted backup/restore result

- Final report: `PG93-recovery-20261228-112903-965-f1949fd1bc2d.json`.
- Result: **passed**.
- Source: `xaciona_pg42_test`.
- Disposable restore: `xaciona_pg93_restore_f1949fd1bc2d_test`.
- Backup: 762,905 bytes; SHA-256 `b16734ce494dfa0d026874f2218ce9047f2e04bb1de695a0ca150be72eac6aff`.
- Restored tables: 34; table-count differences: none.
- Audit chain and cryptographic key markers: verified.
- TOTP ciphertexts decrypted: 2.
- Durable data: 3 entries / 108 bytes; exact manifest match.
- PG-6 waiver identities: 5/5; unclassified missing, orphaned and size-mismatched payloads: 0.
- Source DB, files, keys and production SQLite: unchanged.

### Accepted restart/pool recovery result

Two operator-controlled PostgreSQL restart drills passed. The final recovery run used `PG93-restart-drill-20261228-110915-809-ce094c86da33.json`. The drill held the existing application-facing Psycopg pool open across a manually performed local PostgreSQL service restart and verified a changed postmaster start time, PostgreSQL availability, pool reconnection, read-only query success and unchanged table row counts. The tool did not restart the service or issue database writes.

### Safety and scope

- Staging reads are read-only; restore writes are confined to a generated disposable database.
- The recovery runner removes the disposable restore database and protected temporary backup/key bundle; cleanup failure blocks acceptance.
- The original SQLite production database is not opened or modified.
- The five PG-6 legacy payload bytes remain unavailable and excluded.
- PG-9.3 is not a scheduler, retention system, PITR/replication design or production HA implementation; those broader backup-management requirements remain in PG-11.
- PG-10 production cutover remains separately unauthorized.

See `docs/PG-9.3-DISASTER-RECOVERY.md` for the complete runbook and `docs/PG-9.3-ACCEPTANCE.md` for the final acceptance summary.
