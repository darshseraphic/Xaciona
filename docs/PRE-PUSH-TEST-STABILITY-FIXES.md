# Pre-push test stability fixes

These changes address the failures observed in the full Windows pytest run after the repository-readiness patch.

## What changed

- Removed the redundant monolithic `tests/test_api.py` integration suite after verifying that its scenarios are represented in the split `tests/test_01_*.py` through `tests/test_17_*.py` suite. The grouped media download/deletion test is covered by the more comprehensive `test_grouped_media_download_zip_and_deleted_attachment_attribution` test in `tests/test_02_messaging.py`.
- Kept the existing session-scoped test database model. The old monolithic module was creating a second first-run administrator fixture after earlier split modules had already completed bootstrap, which caused repeated `needs_setup: false` fixture errors.
- Corrected the duplicate-function hygiene check to detect duplicate definitions within a single Python module. Same-named helpers in different Python modules are correctly isolated by Python's module namespaces.
- Decomposed the PostgreSQL backend into connection adapters and backend/pool orchestration modules, keeping the existing public imports re-exported from `postgresql.py`.
- Moved immutable PG-7 SQL text into `postgresql_security_migration_sql.py`. The two SQL strings were checked byte-for-byte against the original source; their SHA-256 digests remain unchanged. No migration version, SQL statement, or migration checksum was changed.
- Moved audit retention/middleware helpers into `audit_maintenance.py`, retaining the original `app.audit` function entry points as lazy wrappers.
- Updated PostgreSQL backend tests to reset the lazy driver state in its new owner module.

## Safety

No application database, schema, data, SQLite files, PostgreSQL staging database, security keys, audit records, or migration ledger are touched by the installation helper. It only removes `tests/test_api.py` after verifying its exact reviewed SHA-256 and confirming the split test modules and replacement grouped-media test exist.

## Validation performed in the build environment

- Database, migration, provisioning and PG-7 startup-guard tests: **516 passed**.
- Split application integration groups `test_01`–`test_04`: **41 passed**.
- Split application/security groups `test_05`–`test_17`: **100 passed**.
- Repository-hygiene and security-hygiene tests: **13 passed**.
- Focused PostgreSQL backend/migration and audit-retention tests: **91 passed**.
- Python compilation, import checks and source-size checks passed.
- PG-7 SQL fragments were verified identical to the original source and retained their original SHA-256 checksums.

The complete 693-test run did not finish in the Linux build environment because an integration test stalled only when run after the full database-provisioning suite; the affected integration module passed independently and in its split test group. Run the full suite on the target Windows environment before pushing. No full-suite pass is claimed here.
