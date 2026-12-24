# XACIONA PG-8 Final — Consolidated Acceptance Tooling

**Release:** PG-8 Final acceptance tooling  
**Implementation validation:** 455 targeted database, migration, SQLite and PG-7 startup-guard tests passed in the build environment.  
**Workstation acceptance:** Pending execution against the operator's local evidence reports.

## Included

- Offline consolidated verifier for the PG-8.1, PG-8.3, PG-8.4/8.5 and PG-8.6/8.7 JSON evidence reports.
- Validation that all phase reports identify the same local `xaciona_pg*_test` database and `xaciona_app` runtime role.
- Cross-run pool configuration consistency checks for PG-8.2 and PG-8.4 lifecycle settings.
- Verification of required phase checks, pool shutdown indicators and read-only safety flags.
- SHA-256 hashes for all source evidence reports in the final acceptance record.
- Windows PowerShell and CMD launchers that rerun the targeted regression suite before consolidation.
- Updated README status and operator documentation.

## Acceptance boundaries

The final runner does not connect to PostgreSQL or SQLite, obtain credentials, restart services, execute SQL, run migrations, or modify application data. It validates previously generated phase evidence and a fresh targeted regression-test result.

A controlled PostgreSQL restart/recovery drill remains a separate operational exercise. PG-8.7 is a database-layer synthetic read workload, not an HTTP/WebSocket end-to-end test. No index changes are introduced by this release.

**PG-8 Final is not accepted until the Windows runner returns `XACIONA PG-8 FINAL ACCEPTANCE PASSED` and writes a report with `status: passed`. Production cutover remains unauthorized; SQLite remains the production application database.**
