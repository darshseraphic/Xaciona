"""PG-9.3 restored-backup verification for XACIONA PostgreSQL and file storage.

This tool never changes application rows. It verifies a restored disposable
PostgreSQL database, its schema migration ledger, cryptographic continuity, and
an exact copy of the durable file/key data directory.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

KEY_NAMES = ("audit.key", "rate_limit.key", "totp.key")
PG6_DOCUMENTED_UNAVAILABLE_PAYLOADS = 5


class PG93Error(RuntimeError):
    pass


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_durable_data_manifest(data_directory: Path) -> dict[str, dict[str, Any]]:
    """Hash the three paired cryptographic keys and durable files only.

    uploads_tmp is deliberately excluded because it is transient, incomplete
    upload state and is not part of the accepted durable-file contract.
    """
    root = data_directory.resolve(strict=True)
    if not root.is_dir():
        raise PG93Error("The supplied XACIONA data directory is not a directory.")
    manifest: dict[str, dict[str, Any]] = {}
    for name in KEY_NAMES:
        path = root / name
        if path.is_symlink() or not path.is_file():
            raise PG93Error(f"Required cryptographic key is missing or unsafe: {name}")
        manifest[name] = {"bytes": path.stat().st_size, "sha256": _sha256_file(path)}

    files_root = root / "files"
    if files_root.exists():
        if files_root.is_symlink() or not files_root.is_dir():
            raise PG93Error("The durable file-storage path is not a safe directory.")
        for path in sorted(files_root.rglob("*")):
            if path.is_symlink():
                raise PG93Error("Durable file storage contains a symbolic link or reparse-like object.")
            if path.is_dir():
                continue
            if not path.is_file():
                raise PG93Error("Durable file storage contains a non-regular filesystem object.")
            relative = (Path("files") / path.relative_to(files_root)).as_posix()
            if ".." in Path(relative).parts:
                raise PG93Error("Durable file storage contains a path traversal entry.")
            manifest[relative] = {"bytes": path.stat().st_size, "sha256": _sha256_file(path)}
    return manifest


def compare_manifests(
    source: dict[str, dict[str, Any]], restored: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    source_names = set(source)
    restored_names = set(restored)
    mismatches = sorted(
        name for name in source_names & restored_names if source[name] != restored[name]
    )
    only_source = sorted(source_names - restored_names)
    only_restored = sorted(restored_names - source_names)
    names = sorted(set(only_source + only_restored + mismatches))
    return {
        "matches": not names,
        "source_entry_count": len(source),
        "restored_entry_count": len(restored),
        "source_total_bytes": sum(int(item["bytes"]) for item in source.values()),
        "restored_total_bytes": sum(int(item["bytes"]) for item in restored.values()),
        "mismatch_entry_count": len(names),
        "mismatch_path_sha256": [hashlib.sha256(name.encode("utf-8")).hexdigest() for name in names],
    }


def _table_counts(settings: Any, database_name: str) -> dict[str, int]:
    from app.database.backends.postgresql import PostgreSQLBackend

    backend = PostgreSQLBackend(replace(settings, postgres_database=database_name))
    try:
        with backend.transaction() as connection:
            connection.execute("SET TRANSACTION READ ONLY")
            readonly = str(connection.execute("SHOW transaction_read_only").fetchone()[0]).lower()
            if readonly != "on":
                raise PG93Error("Table-count verification transaction is not read-only.")
            connection.execute("SET LOCAL ROLE xaciona_owner")
            names = connection.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema='xaciona' AND table_type='BASE TABLE' ORDER BY table_name"
            ).fetchall()
            counts: dict[str, int] = {}
            for row in names:
                name = str(row[0])
                if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]{0,62}", name):
                    raise PG93Error("Restored database contains an unexpected table identifier.")
                counts[name] = int(
                    connection.execute(f'SELECT COUNT(*) FROM xaciona."{name}"').fetchone()[0]
                )
            return counts
    finally:
        backend.close()


def _file_reference_check(settings: Any, database_name: str, data_directory: Path) -> dict[str, Any]:
    from app.database.backends.postgresql import PostgreSQLBackend

    backend = PostgreSQLBackend(replace(settings, postgres_database=database_name))
    try:
        with backend.transaction() as connection:
            connection.execute("SET TRANSACTION READ ONLY")
            readonly = str(connection.execute("SHOW transaction_read_only").fetchone()[0]).lower()
            if readonly != "on":
                raise PG93Error("File-reference verification transaction is not read-only.")
            connection.execute("SET LOCAL ROLE xaciona_owner")
            rows = connection.execute("SELECT id, size FROM xaciona.files ORDER BY id").fetchall()
    finally:
        backend.close()

    files_root = data_directory / "files"
    referenced: set[str] = set()
    missing: list[str] = []
    size_mismatch: list[str] = []
    for row in rows:
        file_id = str(row["id"])
        if not file_id or Path(file_id).name != file_id or file_id in {".", ".."} or "/" in file_id or "\\" in file_id:
            raise PG93Error("Database contains a file identifier that is unsafe for filesystem verification.")
        referenced.add(file_id)
        path = files_root / file_id
        if path.is_symlink() or not path.is_file():
            missing.append(hashlib.sha256(file_id.encode("utf-8")).hexdigest())
            continue
        expected_size = int(row["size"])
        if path.stat().st_size != expected_size:
            size_mismatch.append(hashlib.sha256(file_id.encode("utf-8")).hexdigest())

    physical: set[str] = set()
    if files_root.exists():
        for path in files_root.iterdir():
            if path.is_symlink():
                raise PG93Error("Restored file store contains a symbolic link or reparse point.")
            if path.is_file():
                physical.add(path.name)
            elif path.is_dir():
                # XACIONA stores completed payloads as flat files keyed by file ID.
                raise PG93Error("Restored file store contains an unexpected nested directory.")
    orphaned = physical - referenced
    return {
        "database_file_reference_count": len(rows),
        "physical_file_count": len(physical),
        "missing_payload_count": len(missing),
        "missing_payload_id_sha256": sorted(missing),
        "size_mismatch_count": len(size_mismatch),
        "size_mismatch_id_sha256": sorted(size_mismatch),
        "orphaned_payload_count": len(orphaned),
        "orphaned_payload_name_sha256": sorted(hashlib.sha256(value.encode("utf-8")).hexdigest() for value in orphaned),
        "documented_pg6_unavailable_payload_count": PG6_DOCUMENTED_UNAVAILABLE_PAYLOADS,
        "missing_count_matches_documented_pg6_exclusion": len(missing) == PG6_DOCUMENTED_UNAVAILABLE_PAYLOADS,
        "exclusion_identity_independently_verified": False,
        "note": "PG-6 accepted five unavailable historical payloads; current missing payload IDs are not classified as those exact exclusions without the migration-time identity manifest.",
    }


def _validate_restart_attestation(path: Path | None, source_database: str) -> bool:
    if path is None:
        return False
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    checks = payload.get("checks", {})
    target = payload.get("target", {})
    return bool(
        payload.get("phase") == "PG-9.3"
        and payload.get("mode") == "controlled_restart_recovery_drill"
        and payload.get("status") == "passed"
        and target.get("database") == source_database
        and checks.get("postgresql_accepted_after_restart") is True
        and checks.get("application_pool_reconnected_after_restart") is True
        and checks.get("read_query_succeeded_after_restart") is True
        and checks.get("no_unexpected_application_row_writes") is True
        and payload.get("production_cutover_authorized") is False
    )


def verify_recovery(
    *,
    source_database: str,
    restore_database: str,
    source_data_directory: Path,
    restored_data_directory: Path,
    backup_file: Path,
    report_path: Path,
    restart_drill_report: Path | None = None,
) -> dict[str, Any]:
    from app.database.config import load_database_settings
    from tools.database_migration.pg7_integrity import verify_restored_database

    settings = load_database_settings()
    if settings.backend != "postgresql" or settings.postgres_user != "xaciona_migrator":
        raise PG93Error("PG-9.3 verification must use PostgreSQL and xaciona_migrator.")
    if settings.postgres_database != restore_database:
        raise PG93Error("PG-9.3 connection target differs from the isolated restore database.")
    if not re.fullmatch(r"xaciona_pg42_[a-z0-9_]+", source_database):
        raise PG93Error("PG-9.3 source must be a local xaciona_pg42_* staging database.")
    if not re.fullmatch(r"xaciona_pg93_restore_[a-f0-9]{8,16}_test", restore_database):
        raise PG93Error("PG-9.3 restore target is not a generated disposable database.")
    if not backup_file.is_file() or backup_file.is_symlink() or backup_file.stat().st_size <= 0:
        raise PG93Error("PG-9.3 custom-format backup artifact is missing, unsafe, or empty.")

    source_manifest = build_durable_data_manifest(source_data_directory)
    restored_manifest = build_durable_data_manifest(restored_data_directory)
    data_manifest = compare_manifests(source_manifest, restored_manifest)
    backup = {"bytes": backup_file.stat().st_size, "sha256": _sha256_file(backup_file)}

    # Existing PG-7 verifier checks the audit key marker, rate-limit marker,
    # append-only audit chain, and decryptability of all restored TOTP ciphertexts.
    crypto = verify_restored_database(target_database=restore_database, staging_data_dir=restored_data_directory)

    from app.database.backends.postgresql import PostgreSQLBackend
    from app.database.backends.postgresql_migrations import postgresql_migration_status

    restored_backend = PostgreSQLBackend(settings)
    try:
        with restored_backend.transaction() as connection:
            connection.execute("SET TRANSACTION READ ONLY")
            readonly = str(connection.execute("SHOW transaction_read_only").fetchone()[0]).lower()
            if readonly != "on":
                raise PG93Error("Migration-ledger verification transaction is not read-only.")
            migration_status = postgresql_migration_status(connection, restored_backend)
    finally:
        restored_backend.close()

    source_counts = _table_counts(settings, source_database)
    restored_counts = _table_counts(settings, restore_database)
    table_differences = {
        table: {"source": source_counts.get(table), "restored": restored_counts.get(table)}
        for table in sorted(set(source_counts) | set(restored_counts))
        if source_counts.get(table) != restored_counts.get(table)
    }
    file_references = _file_reference_check(settings, restore_database, restored_data_directory)
    restart_passed = _validate_restart_attestation(restart_drill_report, source_database)

    db_restore_passed = bool(
        crypto.get("status") == "passed"
        and migration_status.current_version == "0005"
        and migration_status.is_up_to_date
        and not table_differences
        and data_manifest["matches"]
        and file_references["size_mismatch_count"] == 0
        and file_references["orphaned_payload_count"] == 0
    )
    file_refs_complete = file_references["missing_payload_count"] == 0
    passed = db_restore_passed and file_refs_complete and restart_passed
    if passed:
        status = "passed"
    elif db_restore_passed and (not file_refs_complete or not restart_passed):
        status = "review_required"
    else:
        status = "blocked"

    result = {
        "report_version": 1,
        "phase": "PG-9.3",
        "mode": "backup_restore_and_recovery_verification",
        "generated_at": _utc_now(),
        "status": status,
        "source_database": source_database,
        "target": {"database": restore_database, "classification": "isolated_disposable_restore"},
        "backup_artifact": backup,
        "database_restore": {
            "status": "passed" if db_restore_passed else "blocked",
            "schema_migration_current_version": migration_status.current_version,
            "schema_migrations_up_to_date": migration_status.is_up_to_date,
            "restored_table_count": len(restored_counts),
            "source_table_count": len(source_counts),
            "table_count_differences": table_differences,
            "audit_chain_status": crypto.get("audit_chain", {}).get("status"),
            "totp_ciphertexts_decrypted": crypto.get("totp_ciphertexts_decrypted"),
            "cryptographic_key_markers_verified": crypto.get("key_markers_verified"),
        },
        "durable_data_copy": data_manifest,
        "file_payload_references": file_references,
        "controlled_restart_recovery_drill": {
            "status": "passed" if restart_passed else "not_performed_or_not_attested",
            "report": str(restart_drill_report) if restart_drill_report else None,
            "required_before_pg93_acceptance": True,
        },
        "limitations": {
            "uploads_tmp": "not backed up; transient incomplete upload state is intentionally excluded",
            "pg6_unavailable_file_payloads": "five historical payloads remain documented exclusions; exact identity cannot be certified from the count alone",
        },
        "safety": {
            "source_database_modified": False,
            "restore_database_application_rows_modified_by_verifier": False,
            "sqlite_source_modified": False,
            "source_files_modified": False,
            "source_key_files_modified": False,
            "production_cutover_authorized": False,
        },
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify PG-9.3 PostgreSQL/file/key backup restore")
    parser.add_argument("--source-database", required=True)
    parser.add_argument("--restore-database", required=True)
    parser.add_argument("--source-data-directory", required=True, type=Path)
    parser.add_argument("--restored-data-directory", required=True, type=Path)
    parser.add_argument("--backup-file", required=True, type=Path)
    parser.add_argument("--restart-drill-report", type=Path)
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        result = verify_recovery(
            source_database=args.source_database,
            restore_database=args.restore_database,
            source_data_directory=args.source_data_directory,
            restored_data_directory=args.restored_data_directory,
            backup_file=args.backup_file,
            report_path=args.report,
            restart_drill_report=args.restart_drill_report,
        )
        print(json.dumps(result, indent=2, sort_keys=True))
        print(f"Report: {args.report}")
        return 0 if result["status"] == "passed" else 2
    except Exception as exc:
        result = {
            "report_version": 1, "phase": "PG-9.3", "mode": "backup_restore_and_recovery_verification",
            "generated_at": _utc_now(), "status": "blocked",
            "error_type": type(exc).__name__,
            "message": "PG-9.3 restore verification failed; inspect the sanitized report and retained work directory.",
            "safety": {"source_database_modified": False, "sqlite_source_modified": False, "production_cutover_authorized": False},
        }
        try:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(result, indent=2))
            print(f"Report: {args.report}")
        except Exception:
            print(json.dumps(result))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
