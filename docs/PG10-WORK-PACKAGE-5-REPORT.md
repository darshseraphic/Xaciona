# XACIONA Work Package 5

## Result

The synthetic security migration passed on PostgreSQL 18.7. The run used a new private loopback cluster with verify-full TLS and separate migrator and application roles. Production cutover remains unauthorized. PG-7 historical acceptance is unchanged and representative-data acceptance still requires owner authorization.

## Execution evidence

The successful run is `artifacts/pg10-wp5-live-22/`. This directory is excluded from Git and contains synthetic private keys, a database cluster and backup material. Keep it protected and do not publish it.

| Check | Result |
|---|---|
| PG-4 through PG-6 prerequisites | Passed |
| PG-7.1 | Ready with warnings for runtime grants and sequence grants deferred to PG-7.6 |
| PG-7.2 through PG-7.6 | Apply and verify-only passed |
| PG-7.7 | 15 runtime checks passed |
| PG-7.8 | 9 concurrency checks passed |
| Cryptographic continuity | 21 checks passed, including all 10 negative scenarios |
| Strict security reconciliation | 11 projections matched, with no duplicate keys |
| Cross-system reconciliation | 33 of 33 tables matched |
| Schema comparison | 301 constraints, 53 foreign keys and 73 indexes matched |
| Source foreign-key parity | 8 relationships matched |
| Sequence checks | 12 generated identifiers safe on the restored database |
| Backup and recovery | Database, synthetic filesystem and key restoration passed; 2 TOTP ciphertexts decrypted |
| Runtime continuity | 4 checks passed, including migrated rate state |
| Focused pytest | 262 passed, 1 warning |
| Full isolated pytest | 985 passed, 6 skipped, 1 warning in 82.12 seconds |

The warning is the existing Starlette/httpx deprecation. The six skipped tests require the PG-9.2 live PostgreSQL backend and were skipped by the isolated SQLite suite. Full pytest evidence is in `artifacts/pg94-regression/20261229T174843Z-78ec4dd2/`. Focused evidence is in `artifacts/pg94-regression/20261229T174833Z-0577e8e2/`.

Earlier disposable attempts exposed prerequisite scope, permission-window and migration-boundary mismatches. These were corrected in the launcher and phase gates. An initial focused test caught a compatibility issue in the default ledger call, which was corrected before the passing focused and full runs.

## Implementation

The existing PG-7 migration functions remain responsible for all data movement. New code supplies synthetic application-generated security state, a guarded disposable-port selection, read-only Windows DACL inspection and DPAPI protection for a new synthetic credential. The rehearsal compares mapped fields and duplicate keys, verifies catalog definitions and tests rollback-isolated tampering. It restores the database and separate synthetic key and file copies before checking recovery.

PG-6 now supports a guarded rehearsal-only schema boundary. PG-7.1 accepts either the existing metadata-only scope or a fully verified payload transfer. PG-7.6 limits its forward migration to its authorized boundary through 0004.

Changed existing files include `.gitignore`, `scripts/database/pg10_disposable_rehearsal.py`, `tools/database_migration/pg10_rehearsal.py`, `pg6_files_polls.py`, `pg7_hardening.py`, `pg7_key_bootstrap.py`, `pg7_preflight.py`, `pg7_rate_limit.py` and `pg7_rate_limit_reconcile.py`. New implementation files are `scripts/database/pg7_synthetic_fixture.py`, `scripts/database/pg7_runtime_probe.py`, `tools/database_migration/pg10_security_rehearsal.py`, `pg7_rehearsal_evidence.py`, `pg7_rehearsal_target.py`, `pg7_synthetic_windows.py` and `tests/database_migration/test_pg7_rehearsal_evidence.py`.

The working-tree baseline and pre-existing changes were recorded before implementation in `artifacts/pg10-wp5-baseline/`. Existing work was preserved. Synthetic DACL checks allow read-only access by the development sandbox group. They do not establish operational host ACL acceptance. No ACL modifications were made.

## Security and remaining dependencies

All keys, credentials and identities were generated for the rehearsal. No production keys were read. PG-7.4 rejects active session-bound grants; the separate negative test confirmed that gate. The successful source contains expired and consumed grants. The original source snapshot remained unchanged during migration. Security mutations were rolled back, and the chain was verified again.

The retained synthetic clusters and backups require operator-controlled handling. No backup deletion or retention policy change was performed. No real operational alerts, migrations, service changes or cutover were executed.

Before production authorization, the owner must approve a representative-data rehearsal, confirm real key custody and database/key backup pairing, complete PG-9.4 host evidence, perform PG-9.5 load and soak testing and complete PG-9.6 consolidated acceptance. PG-10 cutover remains a separate go/no-go decision.

## Roadmap

PG-3 through PG-8 and PG-9.1 through PG-9.3 retain their historical status. PG-6 retains its five payload exclusions. PG-9.4 remains blocked, PG-9.5 and PG-9.6 remain pending, PG-10 preparation has advanced through the synthetic security rehearsal, PG-11 still needs the approved operating model, and PG-12 remains deferred.

The next implementation unit is representative-data rehearsal planning and approval, including the source inventory, key custody, active-grant expiry and recovery evidence. Resume operational acceptance independently when the required host evidence is available.
