"""Apply the PG-9.2 runtime-only migrations to a disposable PostgreSQL clone.

This utility is deliberately narrower than the general application migration
runner. It accepts only a generated PG-9.2 runtime database on loopback, logs in
as xaciona_migrator, requires the verified staging baseline at 0006, and applies
only the explicitly reviewed pending migrations 0007 and 0008. It never targets the source staging database.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

PHASE = "PG-9.2"
TARGET_DATABASE_RE = re.compile(r"^xaciona_pg92_runtime_[a-f0-9]{12}_test$")
ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost"})
EXPECTED_VERSIONS = ("0001", "0002", "0003", "0004", "0005", "0006", "0007", "0008")
EXPECTED_NAMES = {
    "0001": "postgresql_pg33_application_schema_baseline",
    "0002": "pg6_file_poll_workload_indexes",
    "0003": "pg7_security_audit_runtime_hardening",
    "0004": "pg7_authentication_runtime_privileges",
    "0005": "pg91_scoped_administrator_account_operations",
    "0006": "pg92_scoped_account_deletion_cleanup",
    "0007": "pg92_scoped_member_security_operations",
    "0008": "pg92_scoped_member_account_cleanup",
}
BASELINE_VERSION = "0006"
TARGET_VERSION = "0008"


class PG92PreparationError(RuntimeError):
    """Raised when the disposable clone is not safe or ready for PG-9.2."""


def validate_runtime_target(database: str, host: str, port: int, user: str) -> None:
    """Reject all targets except the PG-9.2-generated disposable clone."""
    if not TARGET_DATABASE_RE.fullmatch(str(database or "")):
        raise PG92PreparationError(
            "PG-9.2 migration preparation is restricted to generated "
            "xaciona_pg92_runtime_<12-hex>_test databases."
        )
    if host not in ALLOWED_HOSTS:
        raise PG92PreparationError("PG-9.2 migration preparation is restricted to loopback PostgreSQL.")
    if int(port) != 5432:
        raise PG92PreparationError("PG-9.2 migration preparation requires PostgreSQL port 5432.")
    if user != "xaciona_migrator":
        raise PG92PreparationError("PG-9.2 migrations must connect as xaciona_migrator.")


def validate_migration_registry(migrations: Iterable[Any]) -> list[dict[str, str]]:
    """Require the reviewed, exact eight-migration registry before applying it."""
    from app.database.backends.postgresql_migrations import _postgresql_migration_checksum
    records = [
        {
            "version": str(item.version),
            "name": str(item.name),
            "checksum": str(_postgresql_migration_checksum(item)),
            "transactional": bool(item.transactional),
        }
        for item in migrations
    ]
    versions = tuple(item["version"] for item in records)
    if versions != EXPECTED_VERSIONS:
        raise PG92PreparationError(
            "Installed migration registry is not the reviewed PG-9.2 sequence "
            "0001-0008; refusing to apply an unexpected migration set."
        )
    for item in records:
        if item["name"] != EXPECTED_NAMES[item["version"]]:
            raise PG92PreparationError(
                f"Migration {item['version']} has an unexpected registered name."
            )
        if not re.fullmatch(r"[0-9a-f]{64}", item["checksum"]):
            raise PG92PreparationError(f"Migration {item['version']} has an invalid SHA-256 checksum.")
        if not item["transactional"]:
            raise PG92PreparationError(
                f"Migration {item['version']} is not transactional; PG-9.2 accepts transactional migrations only."
            )
    return records


def _status_versions(status: Any) -> tuple[str, ...]:
    return tuple(str(item.version) for item in status.applied)


def _pending_versions(status: Any) -> tuple[str, ...]:
    return tuple(str(item.version) for item in status.pending)


def validate_pg92_starting_baseline(status: Any) -> None:
    """Require the verified 0001-0006 staging state before applying 0007 and 0008."""
    if str(status.current_version) != BASELINE_VERSION:
        raise PG92PreparationError(
            f"Disposable clone must begin at migration {BASELINE_VERSION}; "
            f"observed {status.current_version!r}."
        )
    if _status_versions(status) != EXPECTED_VERSIONS[:6]:
        raise PG92PreparationError("Disposable clone does not contain the exact verified 0001-0006 starting prefix.")
    if _pending_versions(status) != EXPECTED_VERSIONS[6:]:
        raise PG92PreparationError("Disposable clone must have only migrations 0007 and 0008 pending.")


def validate_pg92_result(status: Any) -> None:
    """Require migrations 0001-0008, with no pending or unexpected versions."""
    if str(status.current_version) != TARGET_VERSION:
        raise PG92PreparationError(
            f"PG-9.2 preparation did not reach migration {TARGET_VERSION}; "
            f"observed {status.current_version!r}."
        )
    if _status_versions(status) != EXPECTED_VERSIONS:
        raise PG92PreparationError("Final migration ledger does not match the exact reviewed versions 0001-0008.")
    if _pending_versions(status):
        raise PG92PreparationError("Final PG-9.2 migration status still contains pending migrations.")
    if not bool(status.is_up_to_date):
        raise PG92PreparationError("Final PG-9.2 migration status is not up to date.")
    for item in status.applied:
        if str(item.name) != EXPECTED_NAMES[str(item.version)]:
            raise PG92PreparationError(f"Final migration name mismatch at version {item.version}.")
        if not re.fullmatch(r"[0-9a-f]{64}", str(item.checksum)):
            raise PG92PreparationError(f"Final migration checksum is invalid at version {item.version}.")


def _status_payload(status: Any) -> dict[str, Any]:
    return {
        "current_version": status.current_version,
        "is_up_to_date": bool(status.is_up_to_date),
        "applied": [
            {"version": item.version, "name": item.name, "checksum": item.checksum}
            for item in status.applied
        ],
        "pending_versions": [item.version for item in status.pending],
    }


def run(report_path: Path | None = None) -> dict[str, Any]:
    """Apply only the reviewed pending migrations 0007 and 0008 to the validated disposable database."""
    from app.database.config import load_database_settings
    from app.database.backends.postgresql import PostgreSQLBackend
    from app.database.backends.postgresql_migrations import (
        MIGRATOR_ROLE,
        POSTGRESQL_MIGRATIONS,
        initialize_postgresql_schema_and_migrations,
        postgresql_migration_status,
    )

    settings = load_database_settings()
    validate_runtime_target(
        settings.postgres_database,
        settings.postgres_host,
        settings.postgres_port,
        settings.postgres_user,
    )
    if settings.backend != "postgresql":
        raise PG92PreparationError("PG-9.2 preparation requires XACIONA_DB_BACKEND=postgresql.")
    if settings.postgres_user != MIGRATOR_ROLE:
        raise PG92PreparationError("PG-9.2 preparation must use the registered migrator role.")

    registry = validate_migration_registry(POSTGRESQL_MIGRATIONS)
    backend = PostgreSQLBackend(settings)
    before_payload: dict[str, Any] | None = None
    after_payload: dict[str, Any] | None = None
    try:
        with backend.transaction() as connection:
            before = postgresql_migration_status(connection, backend)
            validate_pg92_starting_baseline(before)
            before_payload = _status_payload(before)

            after = initialize_postgresql_schema_and_migrations(connection, backend)
            validate_pg92_result(after)
            after_payload = _status_payload(after)
    finally:
        backend.close()

    result: dict[str, Any] = {
        "phase": PHASE,
        "mode": "apply_pg92_migrations_to_disposable_clone",
        "status": "passed",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "target": {
            "database": settings.postgres_database,
            "host": settings.postgres_host,
            "port": settings.postgres_port,
            "session_role": settings.postgres_user,
            "classification": "generated_disposable_runtime_clone",
        },
        "baseline": before_payload,
        "result": after_payload,
        "migrations_applied": [
            item for item in registry if item["version"] in EXPECTED_VERSIONS[6:]
        ],
        "safety": {
            "source_staging_database_modified": False,
            "sqlite_source_modified": False,
            "application_data_rows_seeded": False,
            "production_cutover_authorized": False,
        },
    }
    if report_path is not None:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = report_path.with_suffix(report_path.suffix + ".tmp")
        temporary.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        temporary.replace(report_path)
    return result


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Apply PG-9.2 migrations 0007 and 0008 to a generated disposable PostgreSQL clone."
    )
    parser.add_argument("--report", type=Path, help="Write a sanitized JSON preparation report.")
    args = parser.parse_args(argv)
    try:
        result = run(args.report)
    except Exception as exc:
        message = str(exc) or "PG-9.2 migration preparation failed."
        password = None
        try:
            from app.database.config import load_database_settings
            password = load_database_settings().postgres_password
        except Exception:
            pass
        if password:
            message = message.replace(str(password), "[REDACTED]")
        failure = {
            "phase": PHASE,
            "mode": "apply_pg92_migrations_to_disposable_clone",
            "status": "blocked",
            "error_type": type(exc).__name__,
            "message": message,
            "production_cutover_authorized": False,
        }
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(failure, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(json.dumps(failure, indent=2, sort_keys=True))
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
