# PG-9.4 Work Package 3

## A. Executive summary

Regression isolation and monitoring resilience were improved. The dashboard now survives unavailable swap counters. Publication cleanup preserves another writer's partial file when exclusive creation fails. The final suite has seven remaining hard-link failures. **PG-9.4 remains BLOCKED** and full regression acceptance remains open.

## B. Working-tree baseline

Before editing, `git status --short`, tracked changes, the complete untracked file list, a binary tracked diff and SHA-256 hashes of changed/untracked files were saved under `artifacts/pg94-wp3-baseline/`. Existing modifications were preserved. No reset, stash, staging or discard was performed. The [work-package change inventory](../artifacts/pg94-wp3-evidence/change-inventory.json) records before/after hashes against this baseline.

## C. Files modified

- `scripts/database/pg94_regression_verify.py` and `pg94_test_guard/sitecustomize.py` under the same directory — allowlisted subprocess environment and Python network guard.
- `app/server_monitor.py` — preserve other metrics when swap counters are unavailable.
- `app/static/app-foundation.js`, `app/static/app-server-settings.js`, `app/static/app.js`, `app/static/index.html` — render unavailable swap explicitly and refresh asset cache versions.
- `tools/database_migration/pg4_accounts.py`, `pg4_account_state.py`, `pg4_runtime_acceptance.py`, `pg4_preflight.py`, `pg5_messaging.py`, `pg5_runtime_acceptance.py` — clean up partial reports only after successful exclusive creation.
- `tests/database/test_pg94_regression_isolation.py`, `tests/test_server_monitor_resilience.py`, `tests/server-monitor-ui.test.js`, `tests/database_migration/test_publication_cleanup_ownership.py` — focused regression coverage.
- This report, `docs/PG94-IMPLEMENTATION-REPORT.md` and `docs/POSTGRESQL-MIGRATION-ROADMAP.md` — status and evidence references.

## D. Environment isolation review

The reusable `build_test_environment` constructs the child environment from a runtime allowlist. Database URLs, libpq settings, XACIONA database credentials, PG-9.4 webhook URLs, proxy settings and inherited Python/pytest overrides are excluded. SQLite and temporary application data are explicitly configured. Home and application-data directories point into the temporary tree. The runner disables third-party pytest plugin autoloading and uses the repository's guard.

The guard rejects Python SQLite connections outside the temporary tree, recognized database-file opens outside it, and non-loopback Python socket connections and DNS requests. Tests exercise a rejected path, a rejected SQLite URI and rejected external DNS using synthetic values. The final suite recorded 6,662 allowed SQLite connections and zero denied connections, file opens or network requests in the main test process. Separate negative-test subprocesses deliberately exercise rejection. Python audit hooks do not constrain arbitrary native code or provide an OS security boundary. Use OS isolation for untrusted code.

## E. Monitoring resilience review

Expected `OSError`, `NotImplementedError` and Windows PDH counter errors from `swap_memory()` yield `swap_available=false` and null swap values. Unrelated runtime errors still propagate. CPU, RAM, process, network and GPU metrics retain their existing fields. Both frontend implementations display “Swap unavailable” and preserve genuine zero measurements. Both admin endpoints were exercised with a failed swap probe.

## F. Hard-link investigation

Six report writers and the PG-6 blob publisher use same-directory temporary files and `os.link` for atomic no-overwrite publication. The report writers previously unlinked a partial file even if exclusive creation failed during a race. The ownership flag fixes that case. Tests simulate competing creators and destination collisions across all six writers. The PG-6 copy opens its partial exclusively before entering its cleanup block and retains its checksum and idempotency checks.

All seven remaining failures reach `os.link` and receive WinError 5. An independent synthetic workspace probe confirms normal file writes succeed and hard-link creation is denied. The intended host has not been tested, so the exact host policy remains unknown. No publication implementation was replaced.

If the intended Windows host also denies hard links, evaluate same-directory `os.rename` on Windows, where an existing destination causes failure. Verify atomicity, collision handling, cleanup and filesystem support on that host. POSIX `os.rename` can overwrite destinations, so a cross-platform implementation needs a separately validated no-replace primitive or the existing hard-link path. Do not use ordinary replacement or check-then-write. The [Python documentation](https://docs.python.org/3.14/library/os.html#os.rename) describes the platform differences.

## G. Focused test results

- `.\.venv\Scripts\python.exe scripts/database/pg94_regression_verify.py tests/database/test_pg94_regression_isolation.py tests/test_server_monitor_resilience.py tests/test_03_server_uploads.py tests/test_10_static_delivery.py tests/database_migration/test_publication_cleanup_ownership.py` returned **28 passed, 0 failed, 0 errors, 0 skipped**, one dependency warning. [Log and JUnit directory](../artifacts/pg94-regression/20261229T162853Z-752ffd45/).
- `node --test tests/server-monitor-ui.test.js`, with the sanitized environment, returned **2 passed, 0 failed, 0 skipped**. [TAP output](../artifacts/pg94-wp3-node-final/node-test.tap).
- The seven previously failing publication tests were also run individually through the runner and returned **0 passed, 7 failed** with the same hard-link denial. [Publication log](../artifacts/pg94-regression/20261229T162404Z-4a4029ae/pytest-output.log). The final full suite repeated these failures after the cleanup fix.

## H. Full regression results

`.\.venv\Scripts\python.exe scripts/database/pg94_regression_verify.py` returned **957 passed, 7 failed, 0 errors, 6 skipped**, one warning, exit code 1, in 68.57 seconds. [Complete log](../artifacts/pg94-regression/20261229T162900Z-62d1da20/pytest-output.log) and [JUnit](../artifacts/pg94-regression/20261229T162900Z-62d1da20/junit.xml) are retained. The six skips require an isolated live PostgreSQL clone. No tests were weakened.

The seven failures are the two PG-4 account-state report tests, the two PG-4.2 import tests, the PG-5 messaging report test, the PG-5 runtime report test and the PG-6 blob copy test. Each reports the same denied hard-link operation. The two previous dashboard failures now pass.

## I. Security review

Application test data is temporary and the test runner does not inherit database or alert configuration. The guard's scope is Python audit events. No real alerts, live PostgreSQL operations, service changes, ACL changes, certificate installation, credential rotation, backup deletion or cutover were performed. No PG-9.5 load tests were run.

## J. Remaining blockers

Full regression requires an authorized environment with hard-link support. The seven failures remain unresolved there. PG-9.4 also retains its previously documented host identity, ACL, health, alert, TLS, retention and staging-evidence blockers.

## K. Migration roadmap

PG-3 through PG-9.3 retain their recorded acceptance states. PG-9.4 remains BLOCKED. PG-9.5 and PG-9.6 remain gated, PG-10 remains unauthorized, PG-11 remains separately tracked and PG-12 remains deferred. See [the authoritative roadmap](POSTGRESQL-MIGRATION-ROADMAP.md).

## L. Recommended next work package

Have the host operator run the synthetic hard-link capability probe and full isolated regression on the intended Windows host. If the probe fails there, review a Windows no-replace rename design with concurrency tests before changing publication. Review the resulting evidence before authorizing staging operations.
