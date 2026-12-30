"""PG-7.6: forward-only PostgreSQL security hardening and controlled write APIs."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any

from app.database.backends.postgresql_migrations import (
    POSTGRESQL_MIGRATIONS, initialize_postgresql_schema_and_migrations,
)
from tools.database_migration.pg7_bulk_common import (
    check_migrator_owner, open_backend, read_json, safe_bytes, target_identity,
    utc_now, validate_report, write_json,
)
from tools.database_migration.pg7_audit import _verify_target_chain
from types import SimpleNamespace

PHASE = "PG-7.6"


class PG76Error(RuntimeError):
    pass


def _accepted_migration_state(current: str | None, pending: list[str] | tuple[str, ...]) -> bool:
    """Return whether the installed schema is on a supported forward-only PG-7.6 path."""
    accepted_states = {
        ("0003", ("0004",)),
        ("0002", ("0003", "0004")),
    }
    return (current, tuple(pending)) in accepted_states


def _validate_prerequisites(target_database: str, pg73_apply: Path, pg73_verify: Path,
                             pg74_apply: Path, pg74_verify: Path,
                             pg75_apply: Path, pg75_verify: Path) -> dict[str, Any]:
    required = (
        (pg73_apply, "PG-7.3", "apply"), (pg73_verify, "PG-7.3", "verify_only"),
        (pg74_apply, "PG-7.4", "apply"), (pg74_verify, "PG-7.4", "verify_only"),
        (pg75_apply, "PG-7.5", "apply"), (pg75_verify, "PG-7.5", "verify_only"),
    )
    reports = {}
    for path, phase, mode in required:
        report = validate_report(read_json(path, f"{phase} {mode}"), phase=phase, mode=mode,
                                 target_database=target_database)
        if mode == "apply" and report.get("data_transaction_committed") is not True:
            raise PG76Error(f"{phase} Apply report does not prove a committed transaction.")
        reports[f"{phase}_{mode}"] = report
    p75v = reports["PG-7.5_verify_only"]
    if (p75v.get("audit_chain", {}).get("status") != "verified"
            or p75v.get("startup_guard", {}).get("released") is not True
            or p75v.get("startup_guard", {}).get("ready_marker_signed") is not True):
        raise PG76Error("PG-7.5 independent VerifyOnly must verify the audit chain and sign the staging startup release before PG-7.6.")
    if reports["PG-7.3_verify_only"].get("reconciliation", {}).get("rate_limit_buckets", {}).get("matches") is not True:
        raise PG76Error("PG-7.3 rate-limit reconciliation is not accepted.")
    if reports["PG-7.4_verify_only"].get("active_verification_grants") != 0:
        raise PG76Error("PG-7.4 reports active step-up grants; PG-7.6 is blocked.")
    return {key: value.get("generated_at") for key, value in reports.items()}


def _version_rows(conn) -> list[dict[str, str]]:
    rows = conn.execute("SELECT version,name,checksum FROM xaciona.xaciona_schema_migrations ORDER BY version").fetchall()
    return [{"version": str(r[0]), "name": str(r[1]), "checksum": str(r[2])} for r in rows]


def _privilege_snapshot(conn) -> dict[str, Any]:
    tables = (
        "security_audit_events", "security_audit_checkpoints", "security_audit_chain_state",
        "security_audit_alerts", "security_state", "security_events", "totp_recovery_codes",
        "security_verification_grants", "rate_limit_buckets", "server_settings",
        "users", "login_challenges", "sessions",
    )
    direct: dict[str, Any] = {}
    for table in tables:
        row = conn.execute(
            "SELECT has_table_privilege('xaciona_app',?, 'SELECT'),"
            "has_table_privilege('xaciona_app',?, 'INSERT'),"
            "has_table_privilege('xaciona_app',?, 'UPDATE'),"
            "has_table_privilege('xaciona_app',?, 'DELETE'),"
            "has_table_privilege('xaciona_app',?, 'TRUNCATE'),"
            "has_table_privilege('xaciona_app',?, 'REFERENCES'),"
            "has_table_privilege('xaciona_app',?, 'TRIGGER')",
            tuple(f"xaciona.{table}" for _ in range(7)),
        ).fetchone()
        direct[table] = {k: bool(v) for k, v in zip(
            ("select", "insert", "update", "delete", "truncate", "references", "trigger"), row
        )}
    functions = conn.execute(
        "SELECT p.proname, p.prosecdef, p.proconfig, "
        "has_function_privilege('xaciona_app',p.oid,'EXECUTE') AS app_execute, "
        "pg_get_userbyid(p.proowner) AS owner, "
        "EXISTS (SELECT 1 FROM aclexplode(COALESCE(p.proacl, acldefault('f',p.proowner))) a "
        "        WHERE a.grantee=0 AND a.privilege_type='EXECUTE') AS public_execute "
        "FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace "
        "WHERE n.nspname='xaciona' AND p.proname LIKE 'pg7_%' ORDER BY p.proname"
    ).fetchall()
    function_rows = [{"name": str(r[0]), "security_definer": bool(r[1]),
                      "search_path_pinned": bool(r[2] and any(str(x).startswith("search_path=pg_catalog, xaciona") for x in r[2])),
                      "app_execute": bool(r[3]), "owner": str(r[4]), "public_execute": bool(r[5])} for r in functions]
    sequences = {}
    for table in ("security_events", "totp_recovery_codes"):
        seq = conn.execute("SELECT pg_get_serial_sequence(?, 'id')", (f"xaciona.{table}",)).fetchone()[0]
        if not seq:
            sequences[table] = {"found": False, "usage": False, "select": False, "update": False}
        else:
            grants = conn.execute(
                "SELECT has_sequence_privilege('xaciona_app',?,'USAGE'), "
                "has_sequence_privilege('xaciona_app',?,'SELECT'), "
                "has_sequence_privilege('xaciona_app',?,'UPDATE')", (seq, seq, seq)
            ).fetchone()
            sequences[table] = {"found": True, "usage": bool(grants[0]), "select": bool(grants[1]), "update": bool(grants[2])}
    app_role = conn.execute(
        "SELECT rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls,rolinherit "
        "FROM pg_roles WHERE rolname='xaciona_app'"
    ).fetchone()
    owner_role = conn.execute(
        "SELECT rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls "
        "FROM pg_roles WHERE rolname='xaciona_owner'"
    ).fetchone()
    memberships = int(conn.execute(
        "SELECT COUNT(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.member "
        "WHERE r.rolname='xaciona_app'"
    ).fetchone()[0])
    ledger = conn.execute(
        "SELECT has_table_privilege('xaciona_app','xaciona.xaciona_schema_migrations','SELECT') OR "
        "has_table_privilege('xaciona_app','xaciona.xaciona_schema_migrations','INSERT') OR "
        "has_table_privilege('xaciona_app','xaciona.xaciona_schema_migrations','UPDATE') OR "
        "has_table_privilege('xaciona_app','xaciona.xaciona_schema_migrations','DELETE')"
    ).fetchone()[0]
    schema = conn.execute(
        "SELECT has_schema_privilege('xaciona_app','xaciona','CREATE')"
    ).fetchone()[0]
    settings_cols = {
        col: bool(conn.execute("SELECT has_column_privilege('xaciona_app','xaciona.server_settings',?,'SELECT')", (col,)).fetchone()[0])
        for col in ("key", "value", "updated_at", "updated_by_user_id")
    }
    user_columns = (
        "id", "username", "display_name", "password_hash", "is_admin", "is_active",
        "created_at", "bio", "avatar_mime", "avatar_blob", "username_updated_at",
        "deactivated_until", "totp_enabled", "totp_secret_enc",
        "totp_pending_secret_enc", "totp_last_counter",
    )
    user_update_columns = {
        col: bool(conn.execute(
            "SELECT has_column_privilege('xaciona_app','xaciona.users',?,'UPDATE')", (col,)
        ).fetchone()[0])
        for col in user_columns
    }
    user_column_privileges = {
        col: {
            privilege.lower(): bool(conn.execute(
                "SELECT has_column_privilege('xaciona_app','xaciona.users',?,?)", (col, privilege)
            ).fetchone()[0])
            for privilege in ("INSERT", "REFERENCES")
        }
        for col in user_columns
    }
    app_role_flags = (None if app_role is None else {
        "login": bool(app_role[0]), "superuser": bool(app_role[1]), "createdb": bool(app_role[2]),
        "createrole": bool(app_role[3]), "replication": bool(app_role[4]),
        "bypassrls": bool(app_role[5]), "inherit": bool(app_role[6]),
    })
    owner_role_flags = (None if owner_role is None else {
        "login": bool(owner_role[0]), "superuser": bool(owner_role[1]), "createdb": bool(owner_role[2]),
        "createrole": bool(owner_role[3]), "replication": bool(owner_role[4]), "bypassrls": bool(owner_role[5]),
    })
    return {"tables": direct, "functions": function_rows, "sequences": sequences,
            "migration_ledger_access": bool(ledger), "schema_create": bool(schema),
            "server_settings_select_columns": settings_cols, "users_update_columns": user_update_columns,
            "users_column_privileges": user_column_privileges,
            "application_role": app_role_flags,
            "owner_role": owner_role_flags, "application_role_memberships": memberships}


def _validate_privileges(snapshot: dict[str, Any]) -> None:
    direct = snapshot["tables"]
    for table in ("security_audit_events", "security_audit_checkpoints", "security_audit_chain_state", "security_audit_alerts", "security_state"):
        row = direct[table]
        if not row["select"] or any(row[k] for k in ("insert", "update", "delete", "truncate", "references", "trigger")):
            raise PG76Error(f"Least-privilege audit table policy failed for {table}.")
    rate = direct["rate_limit_buckets"]
    if tuple(rate[k] for k in ("select", "insert", "update", "delete")) != (True, True, True, True) or any(rate[k] for k in ("truncate", "references", "trigger")):
        raise PG76Error("Persistent rate-limit table privileges do not match the reviewed runtime policy.")
    expected = {
        "security_events": (True, True, False, True),
        "totp_recovery_codes": (True, True, True, True),
        "security_verification_grants": (True, True, True, True),
    }
    for table, values in expected.items():
        got = direct[table]
        if tuple(got[k] for k in ("select", "insert", "update", "delete")) != values:
            raise PG76Error(f"Runtime CRUD permission policy failed for {table}.")
        if any(got[k] for k in ("truncate", "references", "trigger")):
            raise PG76Error(f"Forbidden extra runtime permissions exist on {table}.")
    # PG-7.7 exercises the real password/TOTP/session flow. users is readable
    # because the application must validate password hashes and decrypt the
    # encrypted TOTP seed; writes are limited to the replay counter and the two
    # account-reactivation fields. The app cannot create/delete user records.
    users = direct["users"]
    if (not users["select"] or users["insert"] or users["update"] or users["delete"]
            or users["truncate"] or users["references"] or users["trigger"]):
        raise PG76Error("The users table does not match the restricted authentication-read policy.")
    expected_user_updates = {
        "is_active": True, "deactivated_until": True, "totp_last_counter": True,
    }
    actual_user_updates = snapshot["users_update_columns"]
    for column, expected in expected_user_updates.items():
        if actual_user_updates.get(column) is not expected:
            raise PG76Error(f"Required authentication UPDATE privilege is missing or invalid for users.{column}.")
    unexpected_user_updates = sorted(
        column for column, granted in actual_user_updates.items()
        if granted and column not in expected_user_updates
    )
    if unexpected_user_updates:
        raise PG76Error("Unexpected users column UPDATE privileges: " + ", ".join(unexpected_user_updates))
    user_column_privileges = snapshot.get("users_column_privileges")
    if not isinstance(user_column_privileges, dict) or set(user_column_privileges) != set(actual_user_updates):
        raise PG76Error("The users column INSERT/REFERENCES privilege inventory is incomplete.")
    for column, privileges in user_column_privileges.items():
        if privileges.get("insert") or privileges.get("references"):
            raise PG76Error(f"Unexpected users column INSERT/REFERENCES privilege on users.{column}.")
    for table in ("login_challenges", "sessions"):
        row = direct[table]
        if tuple(row[k] for k in ("select", "insert", "update", "delete")) != (True, True, True, True):
            raise PG76Error(f"Authentication runtime CRUD privileges are incomplete for {table}.")
        if any(row[k] for k in ("truncate", "references", "trigger")):
            raise PG76Error(f"Forbidden extra authentication runtime privileges exist on {table}.")
    if snapshot["migration_ledger_access"] or snapshot["schema_create"]:
        raise PG76Error("Application role has migration-ledger or schema-create privileges.")
    app_role = snapshot.get("application_role") or {}
    if (app_role.get("login") is not True or any(app_role.get(flag) for flag in (
            "superuser", "createdb", "createrole", "replication", "bypassrls", "inherit"))
            or snapshot.get("application_role_memberships") != 0):
        raise PG76Error("Application role flags or memberships violate the restricted runtime-role policy.")
    owner_role = snapshot.get("owner_role") or {}
    if (owner_role.get("login") is not False or any(owner_role.get(flag) for flag in (
            "superuser", "createdb", "createrole", "replication", "bypassrls"))):
        raise PG76Error("xaciona_owner must remain a restricted NOLOGIN, non-superuser role.")
    for table, grants in snapshot["sequences"].items():
        if grants.get("found") is not True or grants.get("usage") is not True or grants.get("select") or grants.get("update"):
            raise PG76Error(f"Identity-sequence privileges are not least-privilege for {table}.")
    cols = snapshot["server_settings_select_columns"]
    if (not cols["key"] or not cols["value"] or cols["updated_at"] or cols["updated_by_user_id"]
            or direct["server_settings"]["select"]
            or any(direct["server_settings"][k] for k in ("insert", "update", "delete", "truncate", "references", "trigger"))):
        raise PG76Error("server_settings is not restricted to key/value column reads.")
    functions = snapshot["functions"]
    expected_functions = {
        "pg7_lock_audit_chain_state", "pg7_append_audit_event", "pg7_next_audit_checkpoint_id",
        "pg7_archive_audit_prefix", "pg7_record_audit_integrity_alert", "pg7_ack_audit_alert",
        "pg7_set_rate_limit_cleanup_at", "pg7_set_storage_limit_gb",
    }
    by_name = {f["name"]: f for f in functions}
    if set(by_name) != expected_functions:
        raise PG76Error("The installed PG-7 controlled function inventory is missing or contains unexpected functions.")
    for name in expected_functions:
        f = by_name[name]
        if (not f["security_definer"] or not f["search_path_pinned"] or not f["app_execute"]
                or f["owner"] != "xaciona_owner" or f.get("public_execute") is not False):
            raise PG76Error(f"Controlled function security policy failed for {name}.")


def run_pg76(*, target_database: str, staging_data_dir: Path,
             pg73_apply_report: Path, pg73_verify_report: Path,
             pg74_apply_report: Path, pg74_verify_report: Path,
             pg75_apply_report: Path, pg75_verify_report: Path,
             mode: str = "dry_run", dry_run_report: Path | None = None,
             state_migration_report: Path | None = None, report_path: Path) -> dict[str, Any]:
    if mode not in {"dry_run", "apply", "verify_only"}:
        raise PG76Error("Unsupported PG-7.6 mode.")
    prereq = _validate_prerequisites(target_database, pg73_apply_report, pg73_verify_report,
                                     pg74_apply_report, pg74_verify_report, pg75_apply_report, pg75_verify_report)
    staging_data_dir = Path(staging_data_dir).resolve(strict=True)
    from app.pg7_startup_guard import assert_pg7_audit_chain_ready
    assert_pg7_audit_chain_ready(SimpleNamespace(
        DATA_DIR=staging_data_dir,
        get_database_backend=lambda: SimpleNamespace(name="postgresql"),
    ))
    backend = open_backend(target_database)
    try:
        with backend.transaction() as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            identity = check_migrator_owner(conn)
            target_identity(conn, target_database, read_only=True)
            versions = _version_rows(conn)
            privilege_snapshot = _privilege_snapshot(conn)
            key = safe_bytes(staging_data_dir / "audit.key", "staged audit key")
            from app import audit as audit_module
            previous = audit_module.AUDIT_KEY_PATH
            try:
                audit_module.AUDIT_KEY_PATH = staging_data_dir / "audit.key"
                chain = audit_module.verify_chain(conn)
            finally:
                audit_module.AUDIT_KEY_PATH = previous
            if chain.get("status") != "verified":
                raise PG76Error("PG-7.5 audit chain is not verifiable before PG-7.6.")
            if len(key) != 32:
                raise PG76Error("Staged audit key has an invalid format.")
        applied = {v["version"] for v in versions}
        current = max(applied) if applied else None
        pending = [m.version for m in POSTGRESQL_MIGRATIONS[:4] if m.version not in applied]
        if mode == "dry_run":
            # Existing PG-7 staging databases already have 0003. Fresh staging
            # databases may still have 0002 and will receive both forward-only
            # migrations in order. Never rewrite an applied migration.
            # Compare immutable tuples. The previous implementation put lists
            # inside a set literal, which raises TypeError before validation:
            # "unhashable type: 'list'". Keep the report representation as a
            # JSON-friendly list, but normalize only for the membership check.
            if not _accepted_migration_state(current, pending):
                raise PG76Error(
                    "PG-7.6 expects either schema 0003 with only 0004 pending, "
                    "or schema 0002 with 0003 and 0004 pending."
                )
            report = {"report_version": 1, "phase": PHASE, "mode": mode, "generated_at": utc_now(),
                      "status": "ready_for_apply", "issues": [], "target": {"database": target_database, **identity},
                      "schema_migrations": {"current_version": current, "pending_versions": pending,
                                            "new_version": "0004", "name": "pg7_authentication_runtime_privileges"},
                      "audit_chain": chain, "runtime_privileges_before": privilege_snapshot,
                      "security_functions_installed": "0003" in applied,
                      "authentication_runtime_privileges_pending": True,
                      "sqlite_source_modified": False, "writes_performed": False,
                      "data_transaction_committed": False, "production_cutover_authorized": False,
                      "redis": {"used": False, "required": False, "authoritative": False}}
        elif mode == "apply":
            if dry_run_report is None:
                raise PG76Error("PG-7.6 Apply requires its successful dry-run report.")
            dry = validate_report(read_json(dry_run_report, "PG-7.6 dry-run"), phase=PHASE,
                                  mode="dry_run", target_database=target_database, accepted={"ready_for_apply"})
            pending_authorized = dry.get("schema_migrations", {}).get("pending_versions")
            if pending_authorized not in (["0004"], ["0003", "0004"]):
                raise PG76Error("PG-7.6 dry-run did not authorize the reviewed forward-only migration path to 0004.")
            with backend.transaction() as conn:
                conn.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
                conn.execute("SET LOCAL lock_timeout='20s'")
                conn.execute("SET LOCAL statement_timeout='600s'")
                conn.execute("SET LOCAL synchronous_commit=on")
                # PG-7.6 authorizes through 0004 only. Later migrations require
                # their own acceptance and must never be applied by this phase.
                status = initialize_postgresql_schema_and_migrations(
                    conn, backend, migrations=POSTGRESQL_MIGRATIONS[:4])
                if status.current_version != "0004" or status.pending:
                    raise PG76Error("PostgreSQL authentication runtime privilege migration 0004 did not finish cleanly.")
            with backend.transaction() as conn:
                conn.execute("SET TRANSACTION READ ONLY")
                check_migrator_owner(conn)
                after = _privilege_snapshot(conn)
                _validate_privileges(after)
                versions_after = _version_rows(conn)
                from app import audit as audit_module
                old = audit_module.AUDIT_KEY_PATH
                try:
                    audit_module.AUDIT_KEY_PATH = staging_data_dir / "audit.key"
                    chain_after = audit_module.verify_chain(conn)
                finally:
                    audit_module.AUDIT_KEY_PATH = old
                if chain_after.get("status") != "verified":
                    raise PG76Error("Audit chain verification failed after PG-7.6 hardening.")
            report = {"report_version": 1, "phase": PHASE, "mode": mode, "generated_at": utc_now(),
                      "status": "passed", "issues": [], "target": {"database": target_database},
                      "schema_migrations": {"current_version": "0004", "pending_versions": [], "applied": versions_after},
                      "audit_chain": chain_after, "runtime_privileges": after,
                      "prerequisites": prereq, "security_functions_installed": True,
                      "sqlite_source_modified": False, "writes_performed": True,
                      "data_transaction_committed": True, "production_cutover_authorized": False,
                      "redis": {"used": False, "required": False, "authoritative": False},
                      "prior_dry_run": {"generated_at": dry.get("generated_at")}}
        else:
            if state_migration_report is None:
                raise PG76Error("PG-7.6 VerifyOnly requires the original Apply report.")
            apply = validate_report(read_json(state_migration_report, "PG-7.6 Apply"), phase=PHASE,
                                    mode="apply", target_database=target_database)
            if apply.get("data_transaction_committed") is not True:
                raise PG76Error("Original PG-7.6 Apply report does not confirm a commit.")
            with backend.transaction() as conn:
                conn.execute("SET TRANSACTION READ ONLY")
                identity = check_migrator_owner(conn)
                target_identity(conn, target_database, read_only=True)
                versions_after = _version_rows(conn)
                after = _privilege_snapshot(conn)
                _validate_privileges(after)
                from app import audit as audit_module
                old = audit_module.AUDIT_KEY_PATH
                try:
                    audit_module.AUDIT_KEY_PATH = staging_data_dir / "audit.key"
                    chain_after = audit_module.verify_chain(conn)
                finally:
                    audit_module.AUDIT_KEY_PATH = old
            if "0004" not in {v["version"] for v in versions_after} or chain_after.get("status") != "verified":
                raise PG76Error("PG-7.6 VerifyOnly schema or audit-chain check failed.")
            report = {"report_version": 1, "phase": PHASE, "mode": mode, "generated_at": utc_now(),
                      "status": "passed", "issues": [], "target": {"database": target_database, **identity},
                      "schema_migrations": {"current_version": "0004", "applied": versions_after, "pending_versions": []},
                      "audit_chain": chain_after, "runtime_privileges": after,
                      "prerequisites": prereq, "security_functions_installed": True,
                      "sqlite_source_modified": False, "writes_performed": False,
                      "data_transaction_committed": False, "production_cutover_authorized": False,
                      "redis": {"used": False, "required": False, "authoritative": False},
                      "prior_apply_reference": {"generated_at": apply.get("generated_at")}}
        write_json(report_path, report)
        return report
    finally:
        backend.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="XACIONA PG-7.6 PostgreSQL security hardening")
    parser.add_argument("--target-database", required=True)
    parser.add_argument("--staging-data-directory", required=True, type=Path)
    for name in ("pg73-apply-report", "pg73-verify-report", "pg74-apply-report", "pg74-verify-report", "pg75-apply-report", "pg75-verify-report"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--mode", choices=("dry_run", "apply", "verify_only"), default="dry_run")
    parser.add_argument("--dry-run-report", type=Path)
    parser.add_argument("--state-migration-report", type=Path)
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        report = run_pg76(target_database=args.target_database, staging_data_dir=args.staging_data_directory,
                          pg73_apply_report=args.pg73_apply_report, pg73_verify_report=args.pg73_verify_report,
                          pg74_apply_report=args.pg74_apply_report, pg74_verify_report=args.pg74_verify_report,
                          pg75_apply_report=args.pg75_apply_report, pg75_verify_report=args.pg75_verify_report,
                          mode=args.mode, dry_run_report=args.dry_run_report,
                          state_migration_report=args.state_migration_report, report_path=args.report)
        print(json.dumps(report, indent=2, sort_keys=True))
        print(f"Report: {args.report}")
        return 0 if report["status"] in {"ready_for_apply", "passed"} else 2
    except Exception as exc:
        payload = {"report_version": 1, "phase": PHASE, "mode": args.mode, "generated_at": utc_now(),
                   "status": "blocked", "issues": [{"code": "pg76_blocked", "severity": "error", "message": str(exc)}],
                   "sqlite_source_modified": False, "writes_performed": False, "production_cutover_authorized": False}
        try:
            write_json(args.report, payload)
            print(json.dumps(payload, indent=2))
            print(f"Report: {args.report}")
        except Exception:
            print(json.dumps(payload))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
