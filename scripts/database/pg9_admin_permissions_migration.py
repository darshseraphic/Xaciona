"""Apply the single, forward-only PG-9.1 administrator-operations migration.

The CLI is intentionally restricted to loopback xaciona_*_test databases and
requires the xaciona_migrator login.  Without --apply it performs a read-only
status/preflight check.  With --apply it only proceeds from version 0004 with
exactly migration 0005 pending.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from app.database.config import load_database_settings
from app.database.backends.postgresql import PostgreSQLBackend
from app.database.backends.postgresql_migrations import (
    OWNER_ROLE,
    MIGRATOR_ROLE,
    initialize_postgresql_schema_and_migrations,
    postgresql_migration_status,
)

TARGET_DATABASE_RE = re.compile(r"^xaciona_pg[a-z0-9_]*_test$")
ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost"})
EXPECTED_PENDING = ("0005",)
EXPECTED_CURRENT = "0004"


def _status_payload(status: Any) -> dict[str, Any]:
    return {
        "current_version": status.current_version,
        "applied_versions": [item.version for item in status.applied],
        "pending_versions": [item.version for item in status.pending],
    }


def run(*, apply: bool, report_path: Path | None = None) -> dict[str, Any]:
    settings = load_database_settings()
    if settings.backend != "postgresql":
        raise ValueError("PG-9.1 remediation requires XACIONA_DB_BACKEND=postgresql.")
    if settings.postgres_user != MIGRATOR_ROLE:
        raise ValueError("PG-9.1 remediation must connect as xaciona_migrator.")
    if settings.postgres_host not in ALLOWED_HOSTS:
        raise ValueError("PG-9.1 remediation is restricted to a loopback PostgreSQL host.")
    if not TARGET_DATABASE_RE.fullmatch(settings.postgres_database):
        raise ValueError("PG-9.1 remediation is restricted to xaciona_*_test databases.")
    if settings.postgres_port != 5432:
        raise ValueError("PG-9.1 remediation expects the local PostgreSQL staging port 5432.")

    backend = PostgreSQLBackend(settings)
    try:
        with backend.transaction() as connection:
            before = postgresql_migration_status(connection, backend)
            before_payload = _status_payload(before)
            if before.current_version != EXPECTED_CURRENT or tuple(m.version for m in before.pending) != EXPECTED_PENDING:
                raise ValueError(
                    "Refusing PG-9.1 remediation: expected migration ledger at 0004 with only 0005 pending; "
                    f"observed current={before.current_version!r}, pending={before_payload['pending_versions']!r}."
                )
            if apply:
                after = initialize_postgresql_schema_and_migrations(connection, backend)
                after_payload = _status_payload(after)
                if after.current_version != "0005" or after.pending:
                    raise RuntimeError("PG-9.1 migration 0005 did not leave the ledger at the expected current version.")
            else:
                after_payload = before_payload
        result: dict[str, Any] = {
            "phase": "PG-9.1-remediation",
            "mode": "apply" if apply else "preflight",
            "status": "passed" if apply else "ready_for_apply",
            "target": {
                "database": settings.postgres_database,
                "host": settings.postgres_host,
                "port": settings.postgres_port,
                "session_role": MIGRATOR_ROLE,
                "effective_role_during_migration": OWNER_ROLE,
                "classification": "local_staging_only",
            },
            "before": before_payload,
            "after": after_payload,
            "migration": {
                "version": "0005",
                "name": "pg91_scoped_administrator_account_operations",
                "scope": "scoped SECURITY DEFINER account operations; no broad users-table write grants",
            },
            "safety": {
                "application_data_rows_modified": False,
                "sqlite_source_modified": False,
                "historical_migrations_0001_through_0004_modified": False,
                "historical_audit_records_modified": False,
                "credentials_or_key_files_modified": False,
                "production_cutover_authorized": False,
                "schema_or_privilege_changes_performed": bool(apply),
            },
        }
    finally:
        backend.close()

    if report_path is not None:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PG-9.1 scoped administrator-permission migration 0005")
    parser.add_argument("--apply", action="store_true", help="Apply migration 0005 after strict version/target preflight")
    parser.add_argument("--report", type=Path, help="Write a sanitized JSON result report")
    args = parser.parse_args(argv)
    try:
        result = run(apply=args.apply, report_path=args.report)
    except Exception as exc:
        print(json.dumps({"phase": "PG-9.1-remediation", "status": "blocked", "error_type": type(exc).__name__, "error": str(exc)}, indent=2))
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
