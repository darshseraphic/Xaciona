# PG-12 – BLOCKED: SQLite Legacy-Mode Retirement

**Status** **DEFERRED – OPTIONAL**. Retirement remains blocked until supported installations, cutover and recovery are verified and separately approved.

Decision **BLOCKED – DATA OR RECOVERY REQUIREMENTS NOT SATISFIED**. PostgreSQL production cutover and owner acceptance are unapproved. Existing SQLite installations and recovery remain supported. No runtime support is removed.

## Scope and method

This is a file-level inventory of tracked source and deployment files containing `sqlite` or `officechat.db` (case-insensitive). It includes compatibility guards and explanatory comments, so the count is a conservative candidate count, not a count of independent runtime call sites. Documentation, generated artifacts and local data are excluded. Mixed-purpose files are listed once under their primary role. Review indirect imports and configuration before removal.

| Classification | Files |
|---|---:|
| Production legacy compatibility and deployment | 47 |
| Migration and acceptance tooling | 48 |
| Test-only | 67 |
| Development-only | 2 |
| Total candidates | 164 |
| Unconditionally removable | 0 |

The expanded scan found five additional source/deployment candidates beyond
the original 159. The three UI references were corrected to use the actual
database or an unknown state; they remain listed to preserve the audit trail.
A separate scan found 41 tracked Markdown files mentioning
SQLite, including historical evidence and operator guides. These are
documentation references and are outside the runtime count. The backend
selector `XACIONA_DB_BACKEND` also occurs in 53 tracked source/deployment files;
some are indirect PostgreSQL or test dependencies. Preserve these until their
callers and recovery paths have been reviewed.

## Retirement sequence

1. Obtain independent cutover acceptance, verify full reconciliation and protected key/file recovery, and reconcile any PostgreSQL writes before considering rollback.
2. Obtain owner confirmation that no supported SQLite installation or recovery obligation remains. Until then retain `--sqlite-only`, backend selection, migration tools and compatibility tests.
3. After a separately authorized deprecation period, remove SQLite startup options and deployment guards, then the SQLite backend/schema/migrations and SQL compatibility branches. Migrate or retire SQLite-only tests while retaining PostgreSQL coverage.
4. Preserve migration and recovery tooling for the approved support period, update installation and recovery guides, and verify an older SQLite backup can be recovered using a supported version. Never delete user data as part of code retirement.

## Production legacy compatibility and deployment

The following UI files were also found in the expanded source scan. Their
backend labels must reflect the actual database or report an unknown state.

- `app/static/app-server-settings.js`
- `app/static/app-user-settings.js`
- `app/static/app.js`

- `app/audit.py`
- `app/config.py`
- `app/database/__init__.py`
- `app/database/backends/__init__.py`
- `app/database/backends/postgresql.py`
- `app/database/backends/postgresql_connection.py`
- `app/database/backends/postgresql_migrations.py`
- `app/database/backends/postgresql_schema.py`
- `app/database/backends/postgresql_schema.sql`
- `app/database/backends/postgresql_sql.py`
- `app/database/backends/sqlite.py`
- `app/database/backends/sqlite_migrations.py`
- `app/database/backends/sqlite_schema.py`
- `app/database/config.py`
- `app/database/contracts.py`
- `app/database/errors.py`
- `app/database/manager.py`
- `app/db.py`
- `app/pg7_startup_guard.py`
- `app/privacy.py`
- `app/rate_limit.py`
- `app/routes/account_lifecycle.py`
- `app/routes/admin_accounts.py`
- `app/routes/admin_join_requests.py`
- `app/routes/audit.py`
- `app/routes/auth.py`
- `app/security_factors.py`
- `deployment/provision.py`
- `deployment/serve.py`
- `deployment/windows_native.py`
- `run.py`
- `scripts/bootstrap/windows/bootstrap-xaciona.ps1`
- `scripts/database/windows/PG9-Run-RecoveryAcceptance.ps1`
- `scripts/database/windows/PG9-Run-RuntimeAcceptance.ps1`
- `scripts/database/windows/PG94-Run-OperationalReadiness.ps1`
- `scripts/database/windows/PG94-Test-CredentialStore.ps1`
- `scripts/database/windows/PG94-Test-RoleCredentialStore.ps1`
- `scripts/database/windows/ensure-postgresql-stack.ps1`
- `scripts/database/windows/ensure-postgresql.ps1`
- `scripts/database/windows/initialize-xaciona-database.ps1`
- `scripts/deploy/Xaciona.ComposeInstall.psm1`
- `scripts/deploy/setup.ps1`
- `start.bat`
- `tools/recover_admin_2fa.py`

## Migration and acceptance tooling

- `scripts/database/common/pg94-operational-acceptance-manifest.json`

- `scripts/database/pg10_cutover.py`
- `scripts/database/pg10_disposable_rehearsal.py`
- `scripts/database/pg10_inventory_document.py`
- `scripts/database/pg10_maintenance_probe.py`
- `scripts/database/pg10_representative.py`
- `scripts/database/pg7_synthetic_fixture.py`
- `scripts/database/pg8_connection_lifecycle_acceptance.py`
- `scripts/database/pg8_final_acceptance.py`
- `scripts/database/pg8_health_observability_acceptance.py`
- `scripts/database/pg8_performance_baseline.py`
- `scripts/database/pg8_query_index_load_acceptance.py`
- `scripts/database/pg92_prepare_runtime_clone.py`
- `scripts/database/pg94_alert_dispatch.py`
- `scripts/database/pg94_dashboard.py`
- `scripts/database/pg94_monitoring.py`
- `scripts/database/pg94_operational_acceptance.py`
- `scripts/database/pg94_operational_readiness.py`
- `scripts/database/pg94_operations.py`
- `scripts/database/pg94_regression_verify.py`
- `scripts/database/pg9_admin_permissions_migration.py`
- `scripts/database/pg9_cross_system_acceptance.py`
- `scripts/database/pg9_recovery_verify.py`
- `tools/database_migration/pg10_cutover.py`
- `tools/database_migration/pg10_engine.py`
- `tools/database_migration/pg10_rehearsal.py`
- `tools/database_migration/pg10_representative_handoff.py`
- `tools/database_migration/pg10_representative_intake.py`
- `tools/database_migration/pg10_security_rehearsal.py`
- `tools/database_migration/pg4_account_state.py`
- `tools/database_migration/pg4_accounts.py`
- `tools/database_migration/pg4_preflight.py`
- `tools/database_migration/pg5_messaging.py`
- `tools/database_migration/pg5_preflight.py`
- `tools/database_migration/pg6_files_polls.py`
- `tools/database_migration/pg7_audit.py`
- `tools/database_migration/pg7_bulk_common.py`
- `tools/database_migration/pg7_hardening.py`
- `tools/database_migration/pg7_integrity.py`
- `tools/database_migration/pg7_key_bootstrap.py`
- `tools/database_migration/pg7_key_provision.py`
- `tools/database_migration/pg7_preflight.py`
- `tools/database_migration/pg7_rate_limit.py`
- `tools/database_migration/pg7_rate_limit_reconcile.py`
- `tools/database_migration/pg7_recovery.py`
- `tools/database_migration/pg7_rehearsal_evidence.py`
- `tools/database_migration/pg7_runtime_acceptance.py`
- `tools/diagnostics/pg6_storage_diagnostic.py`

## Test-only

- `.github/workflows/ci.yml`

- `tests/Startup.Bootstrap.Tests.PG2-ACL-Fix.ps1`
- `tests/app/test_pg7_startup_guard.py`
- `tests/database/test_database_config.py`
- `tests/database/test_database_contracts.py`
- `tests/database/test_database_manager.py`
- `tests/database/test_database_startup.py`
- `tests/database/test_pg10_cutover_control.py`
- `tests/database/test_pg82_pool_configuration.py`
- `tests/database/test_pg86_pg87_acceptance.py`
- `tests/database/test_pg8_final_acceptance.py`
- `tests/database/test_pg91_admin_migration.py`
- `tests/database/test_pg91_cross_system_acceptance.py`
- `tests/database/test_pg92_member_security_migration.py`
- `tests/database/test_pg92_pg93_acceptance_tools.py`
- `tests/database/test_pg92_postgresql_runtime.py`
- `tests/database/test_pg92_scoped_delete_migration.py`
- `tests/database/test_pg92_windows_runtime_runner.py`
- `tests/database/test_pg94_alert_dispatch.py`
- `tests/database/test_pg94_dashboard.py`
- `tests/database/test_pg94_monitoring.py`
- `tests/database/test_pg94_operational_readiness.py`
- `tests/database/test_pg94_operations.py`
- `tests/database/test_pg94_regression_isolation.py`
- `tests/database/test_postgres_deployment.py`
- `tests/database/test_postgresql_backend.py`
- `tests/database/test_postgresql_sql_compatibility.py`
- `tests/database/test_postgresql_storage.py`
- `tests/database/test_sqlite_backend.py`
- `tests/database/test_sqlite_migrations.py`
- `tests/database/test_windows_compose_launcher.py`
- `tests/database/test_windows_native_provisioning.py`
- `tests/database_migration/test_pg10_quiesced_capture.py`
- `tests/database_migration/test_pg10_rehearsal.py`
- `tests/database_migration/test_pg10_representative_handoff.py`
- `tests/database_migration/test_pg10_representative_intake.py`
- `tests/database_migration/test_pg4_account_state.py`
- `tests/database_migration/test_pg4_accounts.py`
- `tests/database_migration/test_pg4_preflight.py`
- `tests/database_migration/test_pg5_messaging.py`
- `tests/database_migration/test_pg5_preflight.py`
- `tests/database_migration/test_pg6_files_polls.py`
- `tests/database_migration/test_pg72_key_bootstrap.py`
- `tests/database_migration/test_pg72_provision_report_validation.py`
- `tests/database_migration/test_pg73_rate_limit.py`
- `tests/database_migration/test_pg74_pg75_reliability.py`
- `tests/database_migration/test_pg77_rate_limit_advisory_lock.py`
- `tests/database_migration/test_pg7_bulk_acceptance.py`
- `tests/database_migration/test_pg7_preflight.py`
- `tests/database_migration/test_pg7_rehearsal_evidence.py`
- `tests/database_provisioning/powershell/Startup.Bootstrap.Tests.ps1`
- `tests/database_provisioning/test_launcher_integration.py`
- `tests/database_provisioning/test_startup_bootstrap.py`
- `tests/test_03_server_uploads.py`
- `tests/test_04_sessions.py`
- `tests/test_05_rate_limits.py`
- `tests/test_07_security_hygiene.py`
- `tests/test_09_first_run_setup.py`
- `tests/test_14_security_audit.py`
- `tests/test_ci_dependency_contract.py`
- `tests/test_github_ci_contract.py`
- `tests/test_pg32_database_integration.py`
- `tests/test_postgresql_schema.py`
- `tests/test_presence_privacy.py`
- `tests/test_repository_hygiene.py`
- `tests/test_websocket_rate_limits.py`
- `tests/windows/Invoke-PG2Acceptance.ps1`

## Development-only

- `scripts/database/pg94_test_guard/sitecustomize.py`
- `scripts/testing/release_module_audit.py`
