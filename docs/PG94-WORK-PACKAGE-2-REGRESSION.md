# PG-9.4 regression verification and implementation review

## A. Test results

The command `.\.venv\Scripts\python.exe scripts/database/pg94_regression_verify.py` returned exit code **1** after 70.44 seconds with **935 passed, 9 failed, 0 errors, 6 skipped**, and one dependency deprecation warning. Full output and JUnit XML are in `artifacts/pg94-regression/20261229T155541Z-c0cf8b93/pytest-output.log` and `junit.xml`. An earlier workspace-local run produced the same counts. No tests were skipped or modified to obtain a green result. Full regression acceptance remains open.

The six skips are the PG-9.2 live runtime tests, which require a generated disposable PostgreSQL clone. The isolated SQLite run deliberately did not connect to staging.

The runner uses a unique workspace-local temporary directory and forces SQLite in the child process. The shared fixture creates temporary application data. A Python audit guard restricts SQLite connections and direct opens of SQLite-named files to the temporary tree or in-memory databases. The final run recorded 6,513 allowed connections, zero denied connections and zero denied database-file opens. Inherited database and PG-9.4 credential settings are removed from the child environment. The guard covers Python audit events and recognized database extensions, with no claim of an OS-level boundary for arbitrary native code.

## B. Individual failure investigation

`capabilities.json` in the evidence directory records an independent probe in the same workspace. A regular file write succeeded, `os.link` returned Windows error 5 / errno 13, and `psutil.swap_memory()` raised the same PDH error seen in the tests. The traces and JUnit identify each failing call.

| Test | Evidence and classification |
|---|---|
| `test_pg4_account_state::test_report_writer_never_overwrites_existing_report` | `os.link(temporary, destination)` denied. Environment capability restriction affecting report publication. |
| `test_pg4_account_state::test_runtime_report_writer_does_not_overwrite` | Same denied hard link in runtime report writer. Environment capability restriction. |
| `test_pg4_accounts::test_pg42_dry_run_never_writes_and_apply_preserves_user_fields` | Report publication fails at `os.link`. Environment capability restriction. |
| `test_pg4_accounts::test_pg42_verify_only_compares_existing_import_without_writes` | Report publication fails at `os.link`. Environment capability restriction. |
| `test_pg5_messaging::test_report_writer_refuses_overwrite_and_report_has_no_message_content` | Report publication fails at `os.link`. Environment capability restriction. |
| `test_pg5_runtime_acceptance::test_runtime_report_writer_is_exclusive_and_sanitized` | Runtime report publication fails at `os.link`. Environment capability restriction. |
| `test_pg6_files_polls::test_copy_blob_streams_verifies_and_is_idempotent_without_overwrite` | `os.link(part, target_path)` denied during exclusive file publication. Environment capability restriction. |
| `test_03_server_uploads::test_admin_server_dashboard_and_storage_quota` | `psutil.swap_memory` raises `PdhAddEnglishCounterW failed`. Environment trigger and application robustness defect because the dashboard propagates the exception. |
| `test_03_server_uploads::test_upload_remaining_reservation_is_portable_and_tracks_received_bytes` | Same unhandled swap counter failure through the dashboard. Same robustness defect. |

The probe proves access denial in this execution environment. It cannot distinguish sandbox policy from another Windows host policy. Hard-link behavior on the intended host remains unverified. The dashboard should report unavailable swap metrics while preserving other metrics and dashboard functionality.

## C. Complete source diff

`artifacts/pg94-regression/20261229T155541Z-c0cf8b93/pg94-source.patch` contains the full tracked HEAD-to-working-tree diff and untracked PG-9.4 files as new-file diffs. The adjacent scope manifest lists the untracked files. The working tree already contained changes before this work. The tracked diff includes those edits and cannot attribute them individually to PG-9.4. No files were staged. Recreate with `.\.venv\Scripts\python.exe scripts/database/pg94_export_diff.py <output.patch>`. `git apply --reverse --check` succeeded against the exported patch and current working tree.

## D. Security and compatibility review

- SSL mode validation accepts existing libpq modes. `verify-full` provides certificate-chain and hostname verification in libpq. Other modes do not provide the same guarantee. The existing default remains unchanged for compatibility, so operators must explicitly select `verify-full` for secure deployment.
- `XACIONA_DB_SSL_ROOT_CERT` and its `DATABASE_SSL_ROOT_CERT` alias are forwarded as `sslrootcert` through the same connection keyword arguments passed to `ConnectionPool`. The focused fake-driver test verifies forwarding. Real certificate-chain and hostname rejection require a live isolated TLS endpoint and remain unverified here.
- PostgreSQL documents the hostname and trust checks in its [libpq SSL documentation](https://www.postgresql.org/docs/18/libpq-ssl.html). GSS encryption can take precedence over SSL when available. If the deployment specifically requires TLS, verify the negotiated transport and consider the documented `gssencmode=disable` connection setting in a separately reviewed configuration change. The application currently does not expose that setting.
- Empty and unknown check statuses cannot yield a passing aggregate. OA-6 requires matching stage identities, schema version, required checks or eight distinct drill IDs, and passing results. OA-5 hashes bind its inputs to the selected OA-2–OA-4 reports. A changed upstream report invalidates OA-5.
- OA-6 requires both operator identity and explicit approval, and blocks approval when evidence is incomplete. The recorded identity is an operator assertion, not cryptographic authentication. Cutover remains unauthorized.
- Retention policy evidence requires an approver and timezone-aware approval time, matching configured periods and a successful scheduler check. The template leaves periods blank. The collector does not delete files. A task action classification is not independent proof of actual retention enforcement.
- The socket-pair EOF probe and a fresh read-only query are synthetic evidence. They do not prove recovery of an interrupted application pool.

## E. Status and configuration safety

**PG-9.4 BLOCKED.** No production or staging database settings, services, ACLs, certificates or retention policies were changed by this work. Test backend settings were process-local. No live PostgreSQL connection, migration, cutover or PG-9.5 load test was run. External database state was not independently inspected.

## F. Operator-controlled tasks

Resolve the service and ACL deviations, approve retention and enforcement, configure trusted PostgreSQL TLS and application settings, start the isolated application and configure an approved alert receiver. Collect fresh OA-1–OA-5 evidence and review OA-6. Obtain a host-level hard-link capability check and full regression run on an authorized environment. Configure or verify Windows performance counters with the host administrator.

## G. Recommended next unit

Add a focused resilience change for unavailable swap metrics in `app/server_monitor.py` with a regression test, then rerun the full suite in an authorized environment. Review the seven hard-link failures on the intended host before deciding whether any portable publication change is needed. Preserve exclusive publication and no-overwrite guarantees.
