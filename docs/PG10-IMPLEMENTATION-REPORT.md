# PG-10 implementation report

## Status

Work Package 4 delivered a repeatable synthetic PostgreSQL rehearsal and strict comparison tooling. **Production cutover remains unauthorized.** PG-9.4 is blocked, and PG-9.5 and PG-9.6 have not started. This is implementation progress, with representative security-history and operator evidence outstanding.

## Baseline and attribution

The initial working-tree status, tracked changes, untracked files, prior tracked patch and file hashes are preserved in `artifacts/pg10-wp4-baseline/`. Existing work was retained. Several modified phase files already contained WP-3 changes, so the current Git diff includes both sets of changes. Compare against the baseline before attributing edits.

## Existing functionality

PG-4 imports accounts, account state and unexpired sessions with identifier preservation. PG-5 handles groups, memberships, messages and their relationships. PG-6 handles file metadata, streaming payloads, uploads and polls. PG-7 handles security records, key continuity and audit verification. PG-9 supplies cross-system checks, runtime acceptance and backup/restore evidence. The existing PG-9.1 fingerprints intentionally exclude sensitive fields and treat live-source drift as informational.

## Changes delivered

- Added snapshot preparation, source inventory, explicit TLS-verified loopback target checks and strict row reconciliation in `tools/database_migration/pg10_rehearsal.py` and its CLI.
- Added the legacy `deleted_for_everyone` schema default to a separate prepared copy when absent. The current SQLite schema lacks this column, while PG-5 expects it.
- Added a conflict-safe copy of the application `storage_limit_gb` setting. PG-7 migrates its own scoped settings and did not cover this setting.
- Added an opt-in private PostgreSQL cluster runner and an inventory document generator. The runner exercises the existing migration and runtime tools against synthetic data.
- Added exclusive publication using Windows non-replacing rename and POSIX hard links. Applied it to the affected PG-4/PG-5 report writers and PG-6 blob publication. The Windows live run exposed the hard-link restriction. Existing destination protection and cleanup remain in place.
- Fixed PG-4 runtime acceptance to read the deletion row count before releasing the PostgreSQL connection lease.
- Added focused tests and updated the publication race test to intercept the platform-specific primitive while retaining the same no-overwrite assertion.

## Verification

The live run in `artifacts/pg10-wp4-live-29/` used PostgreSQL 18, SCRAM and hostname-verified TLS in a newly created cluster. PG-4, PG-5 and PG-6 apply/verify and runtime probes passed. All 33 mapped table comparisons passed. One synthetic file and one poll with a vote were migrated. PG-7 security tables contained no representative history, and the PG-7 migration sequence was not rehearsed. The runner stopped its private cluster.

Focused tests passed 96 with one deprecation warning. Evidence is in `artifacts/pg94-regression/20261229T171334Z-13e4f5a0/`. The final full regression passed 979, skipped 6 and reported one deprecation warning in 61.63 seconds. Evidence is in `artifacts/pg94-regression/20261229T171226Z-2716da81/`. The preceding full run had six failures because a race test patched only `os.link` after Windows publication switched to `os.rename`. The test now intercepts the actual primitive.

The earlier WP-3 seven hard-link failures remain a host-verification item. The Windows publication change passed the current workspace tests and live synthetic run, but intended-host verification and owner acceptance remain outstanding. No skips were added.

## Security and remaining dependencies

The new backup inventory verifies custom-format archive checksums when an expected digest is supplied. The synthetic runner also restored a new dump into a second disposable database and matched all 33 tables. Filesystem and key restoration remain separate checks.

The final run in `artifacts/pg10-wp4-live-29/` passed in 10.13 seconds with a parent peak working set of 123,342,848 bytes. Its `backup-restore.json` records the database restore result.

The new target gate requires a literal loopback address, unique rehearsal database naming, explicit credentials and CA, verified hostname, restricted migrator identity and PostgreSQL 18. Reconciliation emits counts and comparisons only. The runner clears inherited application and libpq configuration before connections and uses only its newly created cluster. The setting copy never overwrites a conflicting row. PostgreSQL and SQLite production configuration, services and data were unchanged.

Remaining work includes a representative authorized-copy rehearsal with actual security history and original keys, PG-7 verification, exact constraint-definition and sequence review, host publication evidence, operational approvals, realistic throughput measurements and PG-11 recovery operations. No production or staging target was used.

## Roadmap and next unit

PG-3 through PG-8 and PG-9.1 through PG-9.3 retain their historical acceptance, including the five PG-6 payload exclusions. PG-9.4 remains blocked. PG-9.5 and PG-9.6 remain pending. PG-10 preparation is in progress, with cutover unauthorized. PG-11 remains a separate backup and recovery operating model. PG-12 remains deferred.

Next, rehearse PG-7 with synthetic but cryptographically valid audit, rate-limit and TOTP records and verify the key continuity and failure paths. Then use an owner-authorized representative copy for capacity and reconciliation evidence when the operational gates permit it.

## Work Package 4 file inventory

New files

- `tools/database_migration/pg10_rehearsal.py`
- `tools/database_migration/exclusive_publication.py`
- `scripts/database/pg10_rehearsal.py`
- `scripts/database/pg10_disposable_rehearsal.py`
- `scripts/database/pg10_inventory_document.py`
- `tests/database_migration/test_pg10_rehearsal.py`
- `docs/PG10-MIGRATION-ENGINE-AUDIT.md`
- `docs/PG10-MIGRATION-REHEARSAL.md`
- `docs/PG10-DATA-RECONCILIATION.md`
- `docs/PG10-CUTOVER-AND-ROLLBACK.md`
- `docs/PG10-IMPLEMENTATION-REPORT.md`

Existing files updated

- `.gitignore`
- `docs/POSTGRESQL-MIGRATION-ROADMAP.md`
- `tests/database_migration/test_publication_cleanup_ownership.py`
- `tools/database_migration/pg4_accounts.py`
- `tools/database_migration/pg4_account_state.py`
- `tools/database_migration/pg4_preflight.py`
- `tools/database_migration/pg4_runtime_acceptance.py`
- `tools/database_migration/pg5_messaging.py`
- `tools/database_migration/pg5_runtime_acceptance.py`
- `tools/database_migration/pg6_files_polls.py`

The baseline hash comparison confirmed that other previously modified files retained their original contents. Generated evidence is under `artifacts/`. Private disposable cluster material is excluded from Git.

## Phase status

| Phase | Status |
|---|---|
| PG-3, PG-4, PG-5 | Historically accepted |
| PG-6 | Historically accepted with five documented payload exclusions |
| PG-7, PG-8 | Historically accepted |
| PG-9.1, PG-9.2, PG-9.3 | Historically accepted |
| PG-9.4 | Blocked pending host evidence and owner acceptance |
| PG-9.5, PG-9.6 | Not started |
| PG-10 | Preparation and synthetic rehearsal in progress. Cutover unauthorized |
| PG-11 | Full backup and recovery operating model pending |
| PG-12 | Deferred |

## WP-5 security rehearsal

The PostgreSQL 18.7 synthetic PG-7 rehearsal passed, including linked audit checkpoints, cryptographic negative checks, strict reconciliation, catalog and sequence checks, and database/key recovery. The full isolated regression result was 985 passed and 6 skipped. See [the WP-5 report](PG10-WORK-PACKAGE-5-REPORT.md) for evidence, limitations and remaining approvals.

Production cutover remains unauthorized. PG-9.4 operational acceptance remains blocked.
