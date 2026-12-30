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

    # Compare the actual applied prefix on the source and restored databases.
    # A staging database may legitimately be at 0006 while this application
    # registry contains 0007 and 0008; recovery must not apply pending migrations.
    source_ledger = _migration_ledger_snapshot(settings, source_database)
    restored_ledger = _migration_ledger_snapshot(settings, restore_database)
    migration_ledger_comparison = compare_migration_ledgers(source_ledger, restored_ledger)
    migration_current_version = restored_ledger["current_version"]
    migration_up_to_date = restored_ledger["up_to_date_with_application_registry"]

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
        and migration_ledger_comparison["matches"]
        and source_ledger["current_version"] == restored_ledger["current_version"]
        and not table_differences
        and data_manifest["matches"]
        and file_references["size_mismatch_count"] == 0
        and file_references["orphaned_payload_count"] == 0
    )
    file_refs_complete = file_references["all_missing_payloads_are_documented_pg6_exclusions"]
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
            "schema_migration_current_version": migration_current_version,
            "schema_migrations_up_to_date": migration_up_to_date,
            "source_schema_migration_current_version": source_ledger["current_version"],
            "migration_ledger_matches_source": migration_ledger_comparison["matches"],
            "migration_ledger_mismatch_count": migration_ledger_comparison["mismatch_count"],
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
            "pg6_unavailable_file_payloads": "historical unavailable payload identities were checked against the versioned SHA-256 waiver manifest",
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




# PG93_COMPLETION_PATCH_V1
# The PG-9.3 verifier must accept a checksum-valid contiguous applied prefix
# and compare the restored ledger against the source ledger. It must not apply
# migrations 0007/0008 during recovery acceptance.
def _pg93_record_value(record: Any, name: str) -> Any:
    if isinstance(record, dict):
        return record.get(name)
    return getattr(record, name, None)


def _migration_ledger_identity(records: Any, registry: Any) -> dict[str, Any]:
    from app.database.backends.postgresql_migrations import _postgresql_migration_checksum

    applied = list(records or ())
    registered = list(registry or ())
    if len(applied) > len(registered):
        raise PG93Error("Applied migration history is not a contiguous registry prefix.")

    normalized: list[dict[str, str]] = []
    for index, (record, migration) in enumerate(zip(applied, registered)):
        expected_version = str(_pg93_record_value(migration, "version"))
        actual_version = str(_pg93_record_value(record, "version"))
        if actual_version != expected_version:
            raise PG93Error("Applied migration history is not a contiguous registry prefix.")

        expected_name = str(_pg93_record_value(migration, "name"))
        actual_name = str(_pg93_record_value(record, "name"))
        if actual_name != expected_name:
            raise PG93Error("Applied migration name does not match the registered migration.")

        expected_checksum = str(_postgresql_migration_checksum(migration)).lower()
        actual_checksum = str(_pg93_record_value(record, "checksum") or "").lower()
        if not re.fullmatch(r"[0-9a-f]{64}", actual_checksum) or actual_checksum != expected_checksum:
            raise PG93Error("Applied migration checksum does not match the registered checksum.")
        normalized.append({"version": actual_version, "name": actual_name, "checksum": actual_checksum})

    canonical = json.dumps(
        [{"version": item["version"], "checksum": item["checksum"]} for item in normalized],
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    applied_versions = [item["version"] for item in normalized]
    pending_versions = [str(_pg93_record_value(item, "version")) for item in registered[len(applied):]]
    return {
        "current_version": applied_versions[-1] if applied_versions else None,
        "applied_count": len(normalized),
        "applied_versions": applied_versions,
        "pending_versions": pending_versions,
        "up_to_date_with_application_registry": len(applied) == len(registered),
        "ledger_sha256": hashlib.sha256(canonical).hexdigest(),
        "records": normalized,
    }


def compare_migration_ledgers(source: dict[str, Any], restored: dict[str, Any]) -> dict[str, Any]:
    source_records = list(source.get("records") or ())
    restored_records = list(restored.get("records") or ())
    mismatch_count = abs(len(source_records) - len(restored_records))
    for index in range(min(len(source_records), len(restored_records))):
        left = source_records[index]
        right = restored_records[index]
        if (left.get("version"), left.get("checksum")) != (right.get("version"), right.get("checksum")):
            mismatch_count += 1
    matches = mismatch_count == 0 and source.get("ledger_sha256") == restored.get("ledger_sha256")
    return {
        "matches": bool(matches),
        "mismatch_count": mismatch_count,
        "source_applied_count": len(source_records),
        "restored_applied_count": len(restored_records),
        "source_ledger_sha256": source.get("ledger_sha256"),
        "restored_ledger_sha256": restored.get("ledger_sha256"),
    }


def _migration_ledger_snapshot(settings: Any, target_database: str) -> dict[str, Any]:
    from app.database.backends import postgresql as postgresql_module
    from app.database.backends import postgresql_migrations as migrations_module

    backend = postgresql_module.PostgreSQLBackend(replace(settings, postgres_database=target_database))
    try:
        with backend.transaction() as connection:
            connection.execute("SET TRANSACTION READ ONLY")
            readonly = str(connection.execute("SHOW transaction_read_only").fetchone()[0]).lower()
            if readonly not in {"on", "true", "1"}:
                raise PG93Error("Migration-ledger verification transaction is not read-only.")
            status = migrations_module.postgresql_migration_status(connection, backend)
            return _migration_ledger_identity(status.applied, migrations_module.POSTGRESQL_MIGRATIONS)
    finally:
        backend.close()


def reconcile_pg6_waived_file_exclusions(
    missing_payload_id_sha256: Any, manifest_path: Path | None = None
) -> dict[str, Any]:
    manifest = Path(manifest_path) if manifest_path is not None else (
        ROOT / "scripts" / "database" / "pg6_waived_file_payloads.json"
    )
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
        expected = payload["file_id_sha256"]
        valid_schema = (
            payload.get("manifest_version") == 1
            and payload.get("phase") == "PG-6.3"
            and payload.get("identity_algorithm") == "sha256-utf8-file-id"
            and payload.get("provenance") == "PG-6 verify-only acceptance evidence; operator-approved historical payload waiver"
            and isinstance(expected, list)
            and len(expected) == PG6_DOCUMENTED_UNAVAILABLE_PAYLOADS
            and len(set(expected)) == PG6_DOCUMENTED_UNAVAILABLE_PAYLOADS
            and all(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) for value in expected)
        )
        if not valid_schema:
            raise ValueError("invalid manifest schema or provenance")
    except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise PG93Error("PG-6 waiver manifest provenance or schema validation failed.") from exc

    supplied = list(missing_payload_id_sha256 or ())
    if any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value) for value in supplied):
        raise PG93Error("PG-6 missing-payload identity list contains an invalid SHA-256 identity.")
    if len(set(supplied)) != len(supplied):
        raise PG93Error("PG-6 missing-payload identity list contains duplicates.")

    expected_set = set(expected)
    supplied_set = set(supplied)
    matched = supplied_set & expected_set
    unclassified = supplied_set - expected_set
    passed = not unclassified
    return {
        "status": "passed" if passed else "blocked",
        "exclusion_identity_independently_verified": passed,
        "all_missing_payloads_are_documented_pg6_exclusions": passed,
        "matched_historical_exclusion_count": len(matched),
        "unclassified_missing_payload_count": len(unclassified),
        "historical_exclusion_payloads_now_present_count": len(expected_set - supplied_set),
        "missing_count_matches_documented_pg6_exclusion": supplied_set == expected_set,
        "raw_file_ids_in_manifest": False,
    }


# Preserve the source database probe, then classify missing payloads by exact
# historical SHA-256 identity rather than trusting a count-only match.
_pg93_legacy_file_reference_check = _file_reference_check


def _file_reference_check(settings: Any, database_name: str, data_directory: Path) -> dict[str, Any]:
    result = _pg93_legacy_file_reference_check(settings, database_name, data_directory)
    reconciliation = reconcile_pg6_waived_file_exclusions(result.get("missing_payload_id_sha256", ()))
    result.update(reconciliation)
    result["exclusion_identity_independently_verified"] = reconciliation["exclusion_identity_independently_verified"]
    result["all_missing_payloads_are_documented_pg6_exclusions"] = reconciliation["all_missing_payloads_are_documented_pg6_exclusions"]
    result["note"] = "Missing payloads are accepted only when every missing file-ID hash is present in the provenance-validated PG-6 waiver manifest."
    return result


def _validate_restart_attestation(path: Path | None, source_database: str) -> bool:
    if path is None:
        return False
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False
    checks = payload.get("checks", {})
    safety = payload.get("safety", {})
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
        and safety.get("production_cutover_authorized") is False
        and safety.get("service_restart_performed_by_tool") is False
        and safety.get("database_writes_performed_by_tool") is False
    )

if __name__ == "__main__":
    raise SystemExit(main())
