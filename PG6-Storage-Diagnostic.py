#!/usr/bin/env python3
"""Read-only PG-6 diagnostic for XACIONA SQLite file/blob storage.

This script opens the SQLite database in read-only/query-only mode and only
uses directory enumeration and lstat/stat metadata. It does not read file
contents, hash files, alter SQLite, create directories, or modify blobs.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import hashlib
import sqlite3
import stat
import sys
from pathlib import Path
from typing import Any

BLOB_ID_RE = re.compile(r"^[0-9a-f]{32}$", re.IGNORECASE)
REPARSE_POINT = 0x400
MAX_DETAILS = 100


def is_reparse(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(int(getattr(info, "st_file_attributes", 0)) & REPARSE_POINT)


def no_reparse_components(path: Path) -> bool:
    absolute = Path(os.path.abspath(os.fspath(path)))
    for component in reversed([absolute, *absolute.parents]):
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        if is_reparse(info):
            return False
    return True


def sqlite_readonly(path: Path) -> sqlite3.Connection:
    if not path.is_file() or not no_reparse_components(path):
        raise RuntimeError("SQLite database path is missing, not a regular file, or contains a reparse point.")
    uri_path = path.resolve(strict=True).as_posix()
    # SQLite URI filenames use forward slashes on Windows; quote spaces and URI metacharacters.
    from urllib.parse import quote
    uri = "file:" + quote(uri_path, safe="/:\\") + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=15.0, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    connection.execute("PRAGMA trusted_schema=OFF")
    if int(connection.execute("PRAGMA query_only").fetchone()[0]) != 1:
        connection.close()
        raise RuntimeError("Could not enforce SQLite query_only mode.")
    connection.execute("BEGIN")
    return connection


def inspect_bucket(
    connection: sqlite3.Connection,
    *,
    table: str,
    directory: Path,
    expected_size_column: str,
    actual_size_expression: str,
) -> dict[str, Any]:
    if not directory.is_dir() or not no_reparse_components(directory):
        raise RuntimeError(f"Storage directory '{directory.name}' is missing, not a directory, or contains a reparse point.")
    query = f'SELECT id, {expected_size_column}'
    if table == "uploads":
        query += ", received"
    query += f' FROM "{table}" ORDER BY id'

    rows = connection.execute(query).fetchall()
    known: set[str] = set()
    result: dict[str, Any] = {
        "database_rows": len(rows),
        "present_and_size_valid": 0,
        "missing_or_unreadable": [],
        "unsafe_or_invalid": [],
        "size_mismatches": [],
        "orphan_regular_objects": [],
        "orphan_unsafe_objects": [],
    }

    for row in rows:
        object_id = str(row["id"])
        if not BLOB_ID_RE.fullmatch(object_id):
            result["unsafe_or_invalid"].append({"id_sha256": hashlib.sha256(object_id.encode("utf-8", "replace")).hexdigest(), "reason": "invalid opaque storage ID"})
            continue
        known.add(object_id)
        object_path = directory / object_id
        try:
            info = object_path.lstat()
        except OSError as exc:
            result["missing_or_unreadable"].append({"id": object_id, "reason": type(exc).__name__})
            continue
        if is_reparse(info) or not stat.S_ISREG(info.st_mode):
            result["unsafe_or_invalid"].append({"id": object_id, "reason": "not a regular non-reparse file"})
            continue

        actual_size = int(info.st_size)
        if table == "files":
            expected_size = int(row[expected_size_column])
            if actual_size != expected_size:
                result["size_mismatches"].append({
                    "id": object_id,
                    "database_size": expected_size,
                    "stored_size": actual_size,
                })
                continue
        else:
            declared_size = int(row[expected_size_column])
            received = int(row["received"])
            if received < 0 or received > declared_size or actual_size != received:
                result["size_mismatches"].append({
                    "id": object_id,
                    "declared_size": declared_size,
                    "received_in_database": received,
                    "stored_size": actual_size,
                })
                continue
        result["present_and_size_valid"] += 1

    for entry in directory.iterdir():
        try:
            info = entry.lstat()
        except OSError:
            result["orphan_unsafe_objects"].append({"name_redacted": True})
            continue
        if entry.name in known:
            continue
        if stat.S_ISREG(info.st_mode):
            if BLOB_ID_RE.fullmatch(entry.name):
                result["orphan_regular_objects"].append({"id": entry.name})
            else:
                result["orphan_regular_objects"].append({
                    "name_redacted": True,
                    "name_sha256": hashlib.sha256(entry.name.encode("utf-8", "replace")).hexdigest(),
                })
        elif is_reparse(info):
            result["orphan_unsafe_objects"].append({
                "name_redacted": True,
                "name_sha256": hashlib.sha256(entry.name.encode("utf-8", "replace")).hexdigest(),
            })

    # Bound report size when a storage tree is large.
    for key in ("missing_or_unreadable", "unsafe_or_invalid", "size_mismatches",
                "orphan_regular_objects", "orphan_unsafe_objects"):
        all_items = result[key]
        result[key + "_total"] = len(all_items)
        result[key] = all_items[:MAX_DETAILS]
        result[key + "_truncated"] = len(all_items) > MAX_DETAILS
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only XACIONA PG-6 source storage diagnostic")
    parser.add_argument("--database", required=True, type=Path, help="Path to data/officechat.db")
    parser.add_argument("--data-dir", required=True, type=Path, help="XACIONA data directory containing files/ and uploads_tmp/")
    args = parser.parse_args()

    database = args.database.expanduser().absolute()
    data_dir = args.data_dir.expanduser().absolute()
    files_dir = data_dir / "files"
    uploads_dir = data_dir / "uploads_tmp"

    output: dict[str, Any] = {
        "diagnostic": "PG-6 source storage (read-only)",
        "sqlite_modified": False,
        "file_contents_read": False,
        "storage_modified": False,
        "paths": {
            "database_file_name": database.name,
            "data_directory_name": data_dir.name,
            "file_storage_directory_name": files_dir.name,
            "temporary_upload_directory_name": uploads_dir.name,
        },
    }
    connection = None
    try:
        connection = sqlite_readonly(database)
        integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
        output["sqlite_integrity_check"] = integrity
        if integrity.lower() != "ok":
            raise RuntimeError("SQLite integrity_check is not ok; storage inspection stopped.")

        table_names = {str(row[0]) for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        required = {"files", "uploads"}
        missing_tables = sorted(required - table_names)
        if missing_tables:
            raise RuntimeError("SQLite is missing required PG-6 table(s): " + ", ".join(missing_tables))

        output["file_objects"] = inspect_bucket(
            connection,
            table="files",
            directory=files_dir,
            expected_size_column="size",
            actual_size_expression="size",
        )
        output["active_upload_objects"] = inspect_bucket(
            connection,
            table="uploads",
            directory=uploads_dir,
            expected_size_column="size",
            actual_size_expression="received",
        )
        categories = ("missing_or_unreadable_total", "unsafe_or_invalid_total", "size_mismatches_total",
                      "orphan_regular_objects_total", "orphan_unsafe_objects_total")
        has_issues = any(
            int(bucket.get(key, 0)) > 0
            for bucket_name in ("file_objects", "active_upload_objects")
            for bucket in (output[bucket_name],)
            for key in categories
        )
        output["status"] = "needs_reconciliation" if has_issues else "storage_presence_and_sizes_ok"
    except Exception as exc:
        output["status"] = "diagnostic_error"
        output["error"] = str(exc)
    finally:
        if connection is not None:
            try:
                connection.rollback()
            finally:
                connection.close()

    print(json.dumps(output, indent=2, ensure_ascii=True))
    return 0 if output["status"] == "storage_presence_and_sizes_ok" else 2


if __name__ == "__main__":
    raise SystemExit(main())
