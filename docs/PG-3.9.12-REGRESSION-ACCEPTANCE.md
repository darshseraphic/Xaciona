# PG-3.9.12 — Full Regression Acceptance

## Scope

This phase is backend-focused. It must preserve the frontend and the existing isolated PostgreSQL test database. It is not a production cutover approval.

## Runner

`scripts/database/windows/PG39-Run-Regression.ps1`

The runner orchestrates the existing test suite and DPAPI-aware live PostgreSQL acceptance runners. It does not modify application modules, schema, roles, or credentials.

## Test order

1. `python -m compileall -q app tests`
2. Database/backend/contracts/SQL compatibility/schema/migration tests:
   `pytest -q tests/database tests/test_pg32_database_integration.py tests/test_postgresql_schema.py`
3. SQLite upload/approval regression:
   `pytest -q tests/test_03_server_uploads.py tests/test_17_file_upload_approvals.py`
4. Full suite:
   `pytest -q`
5. Sequential live PostgreSQL regressions through existing DPAPI-aware scripts:
   - `PG39-Run-RuntimeStages567.ps1`
   - `PG39-Run-RuntimeStages8910.ps1`
   - `PG39-Run-Shutdown.ps1`
6. Frontend SHA-256 snapshot comparison.

For SQLite test phases, the orchestrator sets both `XACIONA_DB_BACKEND=sqlite` and `DATABASE_BACKEND=sqlite`, and restores the original process environment afterward. The repository's `tests/conftest.py` creates a temporary `XACIONACHAT_DATA` directory within each pytest process. PostgreSQL live runners execute sequentially, not concurrently, against `xaciona_pg39_test` and their existing DPAPI-managed `xaciona_app` credentials.

## Safety boundaries

- Do not run against the production SQLite database or original PostgreSQL database `xaciona`.
- Do not drop/recreate `xaciona_pg39_test`.
- Do not regenerate audit, rate-limit, TOTP, or recovery-code keys.
- Do not modify frontend assets, templates, HTML, CSS, or JavaScript.
- Do not execute live PostgreSQL runners in parallel.
- If a live runner fails, stop subsequent live reruns and inspect its report/cleanup evidence before retrying.

## Reports

Orchestration logs and the JSON summary are written under:

`%LOCALAPPDATA%\XACIONA\PG39-TestData\reports`

The JSON summary records each step's status, process exit code, log path, frontend snapshot result, and aggregate counts. Each live PG-3.9 runner also writes its own detailed acceptance report.

## Acceptance

PG-3.9.12 passes only when compilation, focused database/backend tests, upload regression, the full pytest suite, all three sequential live PostgreSQL acceptance groups, and frontend integrity verification pass. Skipped live stages produce `failed_or_incomplete`, not a pass.

A pass in this phase completes PG-3 runtime verification only. It does not import production SQLite data, approve PG-10 cutover, or complete backup/recovery work in PG-11.


## Regression-suite isolation correction

`tests/test_api.py` has a legacy module-scoped first-administrator fixture that requires a fresh database. Other modules use the session-scoped administrator fixture from `tests/conftest.py`. The orchestrator now runs `pytest -q --ignore=tests/test_api.py` and `pytest -q tests/test_api.py` in separate Python processes so each receives an independent temporary data directory.

The portability patch restores the shared administrator username after the legacy username-change migration test, updates test expectations for existing stylesheet cache-busting tokens, and gives the PostgreSQL runtime-check CLI a unique function name. No frontend files are changed.
