"""Shared PG-4 through PG-6 execution path for verified disposable targets."""
from contextlib import closing
import os
import time
from tools.database_migration.pg10_rehearsal import (
    validate_target, connect_target, inspect_target, open_source, migrate_storage_setting,
)
from tools.database_migration.pg4_preflight import run_preflight
from tools.database_migration.pg4_accounts import run_pg42_migration
from tools.database_migration.pg4_account_state import run_account_state_migration, _write_report as write_account_report
from tools.database_migration.pg5_preflight import run_pg5_preflight
from tools.database_migration.pg5_messaging import run_pg5_migration, _write_report as write_messaging_report
from tools.database_migration.pg6_files_polls import run_pg6, _write_report as write_files_report

def migrate_core(*, output, snapshot, source_data, target_data, db, port, cert, app_password,
                 migrator_password, expected_system_identifier, security, on_stage, permission_window, runtime_probe, write_report):
    validate_target("127.0.0.1", port, db)
    if (not str(expected_system_identifier).isdecimal()
            or os.environ.get("XACIONA_DB_BACKEND") != "postgresql"
            or os.environ.get("XACIONA_DB_HOST") != "127.0.0.1"
            or os.environ.get("XACIONA_DB_PORT") != str(port)
            or os.environ.get("XACIONA_DB_NAME") != db
            or os.environ.get("XACIONA_DB_SSL_MODE") != "verify-full"
            or os.environ.get("XACIONA_DB_SSL_ROOT_CERT") != str(cert)):
        raise RuntimeError("Explicit verified disposable configuration required")
    source_files, source_tmp = source_data / "files", source_data / "uploads_tmp"
    target_files, target_tmp = target_data / "files", target_data / "uploads_tmp"
    on_stage("target_preflight")
    with closing(connect_target("127.0.0.1", port, db, migrator_password, str(cert))) as target:
        result = inspect_target(target, "127.0.0.1", port, db, require_empty=True,
                                migration_limit=2 if security else None)
        identity = target.execute("SELECT system_identifier::text AS system_id FROM pg_control_system()").fetchone()
        if not identity or identity["system_id"] != str(expected_system_identifier):
            raise RuntimeError("Disposable cluster identity mismatch")
        write_report(output / "target-preflight.json", result)
        if result["status"] != "passed":
            raise RuntimeError("Target preflight blocked")
    on_stage("pg4_preflight")
    os.environ.update({"XACIONA_DB_USER": "xaciona_app", "XACIONA_DB_PASSWORD": app_password})
    preflight = run_preflight(sqlite_path=snapshot, check_postgresql=True)
    write_report(output / "pg41.json", preflight)
    if preflight["status"] != "passed":
        raise RuntimeError("PG-4.1 preflight blocked")
    os.environ.update({"XACIONA_DB_USER": "xaciona_migrator", "XACIONA_DB_PASSWORD": migrator_password})
    on_stage("pg4_users")
    totp_key_path = source_data / "totp.key" if security else None
    result = run_pg42_migration(sqlite_path=snapshot, totp_key_path=totp_key_path,
                               preflight_report_path=output / "pg41.json", report_path=output / "pg42.json", apply=True)
    if result["status"] != "passed":
        raise RuntimeError("PG-4.2 blocked")
    result = run_pg42_migration(sqlite_path=snapshot, totp_key_path=totp_key_path,
        preflight_report_path=output / "pg41.json", report_path=output / "pg42-verify.json", verify_only=True)
    if result["status"] != "passed":
        raise RuntimeError("PG-4 user verification blocked")
    on_stage("pg4_account_state")
    result = run_account_state_migration(sqlite_path=snapshot, totp_key_path=totp_key_path,
        preflight_report_path=output / "pg41.json", user_migration_report_path=output / "pg42-verify.json",
        report_path=output / "pg43-apply.json", apply=True)
    if result["status"] != "passed":
        raise RuntimeError("PG-4 account state blocked")
    write_account_report(output / "pg43-apply.json", result)
    result = run_account_state_migration(sqlite_path=snapshot, totp_key_path=totp_key_path,
        preflight_report_path=output / "pg41.json", user_migration_report_path=output / "pg42-verify.json",
        state_migration_report_path=output / "pg43-apply.json", report_path=output / "pg43-verify.json", verify_only=True)
    if result["status"] != "passed":
        raise RuntimeError("PG-4 account verification blocked")
    write_account_report(output / "pg43-verify.json", result)
    on_stage("pg4_runtime")
    os.environ.update({"XACIONA_DB_USER": "xaciona_app", "XACIONA_DB_PASSWORD": app_password})
    result = runtime_probe("tools.database_migration.pg4_runtime_acceptance", output / "pg46-runtime.json")
    if result["status"] != "passed":
        raise RuntimeError("PG-4 runtime blocked")
    os.environ.update({"XACIONA_DB_USER": "xaciona_migrator", "XACIONA_DB_PASSWORD": migrator_password})
    on_stage("pg5_preflight")
    result = run_pg5_preflight(sqlite_path=snapshot, pg41_report_path=output / "pg41.json",
        pg42_report_path=output / "pg42-verify.json", pg43_report_path=output / "pg43-verify.json",
        pg46_runtime_report_path=output / "pg46-runtime.json")
    write_report(output / "pg51.json", result)
    if result["status"] != "ready_for_apply":
        raise RuntimeError("PG-5 preflight blocked")
    on_stage("pg5_messaging")
    result = run_pg5_migration(sqlite_path=snapshot, preflight_report_path=output / "pg51.json",
                               report_path=output / "pg5-apply.json", apply=True)
    if result["status"] != "passed":
        raise RuntimeError("PG-5 migration blocked")
    write_messaging_report(output / "pg5-apply.json", result)
    result = run_pg5_migration(sqlite_path=snapshot, preflight_report_path=output / "pg51.json",
        state_migration_report_path=output / "pg5-apply.json", report_path=output / "pg5-verify.json", verify_only=True)
    if result["status"] != "passed":
        raise RuntimeError("PG-5 verification blocked")
    write_messaging_report(output / "pg5-verify.json", result)
    on_stage("pg5_runtime")
    os.environ.update({"XACIONA_DB_USER": "xaciona_app", "XACIONA_DB_PASSWORD": app_password})
    result = runtime_probe("tools.database_migration.pg5_runtime_acceptance", output / "pg56-runtime.json")
    if result["status"] != "passed":
        raise RuntimeError("PG-5 runtime blocked")
    os.environ.update({"XACIONA_DB_USER": "xaciona_migrator", "XACIONA_DB_PASSWORD": migrator_password})
    on_stage("pg6_files_polls")
    file_args = dict(sqlite_path=snapshot, source_files_dir=source_files, source_temp_dir=source_tmp,
                     target_files_dir=target_files, target_temp_dir=target_tmp,
                     pg5_data_report=output / "pg5-apply.json", pg5_runtime_report=output / "pg56-runtime.json",
                     rehearsal_boundary=security)
    permission_window("127.0.0.1", port, db, migrator_password, cert, restore=False)
    try:
        result = run_pg6(**file_args, report_path=output / "pg6-apply.json", apply=True)
        write_files_report(output / "pg6-apply.json", result)
        if result["status"] != "passed":
            raise RuntimeError("PG-6 migration blocked")
        result = run_pg6(**file_args, report_path=output / "pg6-verify.json", verify_only=True,
                         state_migration_report=output / "pg6-apply.json")
        write_files_report(output / "pg6-verify.json", result)
        if result["status"] != "passed":
            raise RuntimeError("PG-6 verification blocked")
    finally:
        permission_window("127.0.0.1", port, db, migrator_password, cert, restore=True)
    on_stage("pg6_runtime")
    os.environ.update({"XACIONA_DB_USER": "xaciona_app", "XACIONA_DB_PASSWORD": app_password})
    result = runtime_probe("tools.database_migration.pg6_runtime_acceptance", output / "pg67-runtime.json")
    if result["status"] != "passed":
        raise RuntimeError("PG-6 runtime blocked")
    os.environ.update({"XACIONA_DB_USER": "xaciona_migrator", "XACIONA_DB_PASSWORD": migrator_password})
    on_stage("storage_setting")
    with closing(open_source(snapshot)) as src, closing(connect_target(
        "127.0.0.1", port, db, migrator_password, str(cert), writable=True)) as target:
        try:
            result = migrate_storage_setting(src, target, "127.0.0.1", port, db,
                                             migration_limit=2 if security else None)
            target.commit()
        except BaseException:
            target.rollback()
            raise
        write_report(output / "storage-setting.json", result)
