"""Offline, protected intake for an owner-authorized SQLite copy.

This module never opens a live application database or reads cryptographic keys.
Windows ACLs are inspected only. The owner provisions the protected directory,
offline copy and policy attestation before invoking it.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import sqlite3
import stat
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HEX = re.compile(r"[0-9a-f]{64}\Z")
BLOB_ID = re.compile(r"[0-9a-f]{32}\Z", re.I)
_WORKER_LIVE_EXCLUSION: Path | None = None


class IntakeError(RuntimeError):
    """A safe diagnostic containing a fixed reason code only."""


def _require(condition: bool, code: str) -> None:
    if not condition:
        raise IntakeError(code)


def _plain_path(path: Path) -> Path:
    path = Path(os.path.abspath(path))
    for part in reversed((path, *path.parents)):
        info = part.lstat()
        _require(not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400,
                 "reparse_or_link")
    return path


def _fixed_drive(anchor: str) -> bool:
    function = ctypes.windll.kernel32.GetDriveTypeW
    function.argtypes = [ctypes.c_wchar_p]
    function.restype = ctypes.c_uint
    return function(anchor) == 3


def _configured_live_dir() -> Path:
    if _WORKER_LIVE_EXCLUSION is not None:
        return _WORKER_LIVE_EXCLUSION
    value = next((os.environ[k].strip() for k in ("XACIONACHAT_DATA", "XACIONA_DATA", "OFFICECHAT_DATA")
                  if os.environ.get(k, "").strip()), "data")
    return Path(os.path.abspath(os.path.expanduser(value)))


def _protect(path: Path, root: Path, *, directory: bool = False) -> Path:
    _require(os.name == "nt", "windows_protection_required")
    root, path = Path(os.path.abspath(root)), Path(os.path.abspath(path))
    _require(path.is_relative_to(root) and not root.is_relative_to(ROOT)
             and not ROOT.is_relative_to(root) and root != Path(root.anchor), "outside_protected_root")
    live = _configured_live_dir()
    _require(not root.is_relative_to(live) and not live.is_relative_to(root), "configured_data_directory_forbidden")
    extra_live = os.environ.get("XACIONA_HANDOFF_EXCLUDED_DATA_DIR")
    if extra_live:
        excluded = Path(os.path.abspath(extra_live))
        _require(not root.is_relative_to(excluded) and not excluded.is_relative_to(root),
                 "configured_data_directory_forbidden")
    root, path = _plain_path(root), _plain_path(path)
    _require(root.is_dir(), "protected_root_required")
    _require(not str(root).startswith("\\\\") and _fixed_drive(root.anchor),
             "local_fixed_volume_required")
    for part in (root, *root.parents):
        _require(not (part / ".git").exists(), "git_location_forbidden")
    cloud_roots = [Path(v) for k, v in os.environ.items()
                   if k.upper() in {"ONEDRIVE", "ONEDRIVECONSUMER", "ONEDRIVECOMMERCIAL", "DROPBOX"} and v]
    _require(not any(root.is_relative_to(Path(os.path.abspath(p))) for p in cloud_roots)
             and not any(any(word in p.name.casefold() for word in ("onedrive", "dropbox", "google drive", "icloud"))
                         for p in (root, *root.parents)), "cloud_location_forbidden")
    _require(path.is_dir() if directory else path.is_file(), "wrong_file_type")
    from tools.database_migration.pg7_synthetic_windows import assess
    evidence = assess({"root": root, "item": path}, allow_sandbox_read=False)
    _require(evidence["root"]["acl_protected"] and all(
        not e["reparse_point"] and not e["unexpected_allow_count"] for e in evidence.values()),
        "protected_dacl_required")
    return path


def _sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _readonly(path: Path) -> bool:
    info = path.stat()
    if os.name == "nt":
        return bool(info.st_file_attributes & 1)
    # Production intake still requires Windows protection; useful for portable unit tests.
    return not bool(info.st_mode & 0o222)


def _inside(root: Path, value: str, *, directory: bool = False) -> Path:
    _require(isinstance(value, str) and Path(value).is_absolute(), "absolute_path_required")
    return _protect(Path(value), root, directory=directory)


def load_authorization(path: Path, root: Path, action: str, *, quiesced_capture: bool = False) -> dict:
    path = _protect(path, root)
    _require(path.stat().st_size <= 65536, "authorization_too_large")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        expiry = datetime.fromisoformat(data["expires_at"].replace("Z", "+00:00"))
        valid = expiry.tzinfo is not None and expiry > datetime.now(timezone.utc)
    except (KeyError, ValueError, TypeError):
        raise IntakeError("invalid_authorization") from None
    source_ok = ((data.get("source_kind") == "owner-approved-quiesced-source"
                  and data.get("quiescence_attested") is True and data.get("paired_storage_boundary_attested") is True)
                 if quiesced_capture else (data.get("source_kind") == "owner-provided-offline-copy"
                                           and data.get("offline_copy_attested") is True))
    _require(data.get("version") == 1 and source_ok and data.get("no_cloud_sync_attested") is True
             and isinstance(data.get("approved_by"), str) and bool(data["approved_by"].strip())
             and isinstance(data.get("approval_reference"), str) and bool(data["approval_reference"].strip())
             and isinstance(data.get("allowed_actions"), list) and action in data["allowed_actions"]
             and valid, "authorization_required")
    policy = data.get("encryption_at_rest", {})
    _require(isinstance(policy, dict) and policy.get("status") in {"verified-by-owner", "not-required-by-owner"}
             and isinstance(policy.get("evidence_reference"), str) and bool(policy["evidence_reference"].strip()),
             "encryption_policy_attestation_required")
    return data


def storage_tree(base: Path) -> tuple[dict, list]:
    """Inventory regular files and directories without following links."""
    entries, folders = {}, []
    def fail(error):
        raise error
    for current, directories, names in os.walk(base, followlinks=False, onerror=fail):
        for name in directories + names:
            path = _plain_path(Path(current) / name)
            if path.is_dir():
                folders.append(path.relative_to(base).as_posix())
                continue
            _require(path.is_file() and path.stat().st_nlink == 1, "unsafe_storage_entry")
            entries[path.relative_to(base).as_posix()] = _sha(path)
    return entries, sorted(folders)


def tree_digest(tree: tuple[dict, list]) -> str:
    return hashlib.sha256(json.dumps(tree, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _quiescence_evidence(auth: dict, root: Path, wal: bool) -> dict:
    ref = auth.get("quiescence_evidence")
    _require(isinstance(ref, dict) and isinstance(ref.get("sha256"), str) and HEX.fullmatch(ref["sha256"]),
             "quiescence_evidence_required")
    path = _inside(root, ref.get("path"))
    _require(path.stat().st_size <= 65536 and _sha(path) == ref["sha256"], "quiescence_evidence_mismatch")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeError):
        raise IntakeError("invalid_quiescence_evidence") from None
    _require(isinstance(data, dict) and data.get("status") == "owner-verified"
             and isinstance(data.get("boundary_id"), str) and bool(data["boundary_id"].strip())
             and data.get("source_sha256") == auth.get("source_sha256")
             and data.get("writers_stopped") is True and data.get("paired_storage_same_boundary") is True,
             "quiescence_not_verified")
    checkpoint = data.get("checkpoint")
    if wal:
        _require(isinstance(checkpoint, dict) and checkpoint.get("mode") in {"FULL", "TRUNCATE"}
                 and type(checkpoint.get("busy")) is int and checkpoint["busy"] == 0
                 and type(checkpoint.get("log_frames")) is int and checkpoint["log_frames"] >= 0
                 and type(checkpoint.get("checkpointed_frames")) is int
                 and checkpoint["checkpointed_frames"] == checkpoint["log_frames"], "wal_checkpoint_incomplete")
    return data


def capture_quiesced(authorization: Path, root: Path, output: Path) -> dict:
    """Owner-run capture of an explicitly approved, quiesced source and paired storage.

    This never opens the source for writing. The owner must stop all writers and
    attest the shared consistency boundary before invoking it.
    """
    import shutil

    auth = load_authorization(authorization, root, "capture_quiesced", quiesced_capture=True)
    def source_path(field: str, directory: bool) -> Path:
        value = auth.get(field)
        _require(isinstance(value, str) and Path(value).is_absolute(), "absolute_path_required")
        path = _plain_path(Path(value))
        _require(path.is_dir() if directory else path.is_file(), "wrong_file_type")
        _require(not path.is_relative_to(root.absolute()) and not root.absolute().is_relative_to(path),
                 "source_overlaps_capture_root")
        return path

    source = source_path("source_path", False)
    files = source_path("files_path", True)
    uploads = source_path("uploads_path", True)
    _require(source.stat().st_nlink == 1 and not any(Path(str(source) + suffix).exists()
             for suffix in ("-wal", "-shm", "-journal")), "standalone_quiesced_source_required")
    _require(isinstance(auth.get("source_sha256"), str) and HEX.fullmatch(auth["source_sha256"])
             and _sha(source) == auth["source_sha256"], "source_identity_mismatch")
    with source.open("rb") as stream:
        header = stream.read(20)
    _require(header[:16] == b"SQLite format 3\x00" and (header[18:20] == b"\x01\x01" or
             (header[18:20] == b"\x02\x02" and auth.get("wal_checkpoint_complete_attested") is True)),
             "standalone_or_checkpointed_sqlite_required")
    boundary = _quiescence_evidence(auth, root, header[18:20] == b"\x02\x02")
    # Inventory both trees before copying either one, so changes to the second
    # tree during the first copy cannot be mistaken for the original boundary.
    inventories = [(label, base, *storage_tree(base)) for label, base in
                   (("files", files), ("uploads_tmp", uploads))]
    _require(output.is_absolute() and output.parent.is_relative_to(root) and not output.exists(), "new_output_required")
    _protect(output.parent, root, directory=True)
    output.mkdir(exist_ok=False)
    _protect(output, root, directory=True)
    dest = output / "officechat.db"
    with dest.open("xb"):
        pass
    with closing(_open_immutable(source)) as src, closing(sqlite3.connect(dest)) as dst:
        _require(src.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "source_integrity_failed")
        src.backup(dst)
        _require(dst.execute("PRAGMA journal_mode=DELETE").fetchone()[0].lower() == "delete",
                 "snapshot_journal_mode_invalid")
        _require(dst.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                 and not dst.execute("PRAGMA foreign_key_check").fetchone(), "snapshot_integrity_failed")
    _require(_sha(source) == auth["source_sha256"], "source_changed")
    os.chmod(dest, stat.S_IREAD)

    storage = {}
    for label, base, before, folders in inventories:
        dest_dir = output / label
        dest_dir.mkdir()
        for folder in folders:
            (dest_dir / folder).mkdir(parents=True, exist_ok=True)
        for name in sorted(before):
            target = dest_dir / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with (base / name).open("rb") as src, target.open("xb") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
            _require(_sha(target) == before[name], "storage_copy_mismatch")
            os.chmod(target, stat.S_IREAD)
        _require(storage_tree(base) == (before, folders), "storage_changed")
        _require(storage_tree(dest_dir) == (before, folders), "storage_copy_mismatch")
        storage[label] = {"count": len(before), "inventory_sha256": tree_digest((before, folders))}
    _require(_sha(source) == auth["source_sha256"] and not any(
        Path(str(source) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")), "source_changed")
    _require(all(storage_tree(base) == (before, folders) for _, base, before, folders in inventories), "storage_changed")
    record = {"version": 1, "status": "passed", "boundary_id": boundary["boundary_id"],
              "quiescence_evidence_sha256": auth["quiescence_evidence"]["sha256"],
              "source_sha256": auth["source_sha256"], "snapshot_sha256": _sha(dest),
              "storage": storage, "approval_reference": auth["approval_reference"], "source_opened_read_only": True}
    with (output / "capture.json").open("x", encoding="utf-8") as stream:
        json.dump(record, stream, sort_keys=True, indent=2)
    return {"status": "passed", "capture_created": True}


def verify_capture(authorization: Path, root: Path, output: Path) -> dict:
    """Validate a complete, owner-pinned capture without opening the original source."""
    auth = load_authorization(authorization, root, "verify_capture")
    output = _protect(output, root, directory=True)
    _require((output / "capture.json").is_file(), "capture_incomplete_or_mismatched")
    manifest = _protect(output / "capture.json", root)
    expected = auth.get("capture_sha256")
    _require(isinstance(expected, str) and HEX.fullmatch(expected) and _sha(manifest) == expected,
             "capture_manifest_mismatch")
    record = json.loads(manifest.read_text(encoding="utf-8"))
    source = _offline_source(auth, root)
    _require(record.get("version") == 1 and record.get("status") == "passed"
             and record.get("source_opened_read_only") is True and record.get("boundary_id") == auth.get("boundary_id")
             and bool(record.get("boundary_id")) and record.get("snapshot_sha256") == _sha(source),
             "capture_incomplete_or_mismatched")
    _require(source == output / "officechat.db", "capture_source_mismatch")
    with closing(_open_immutable(source)) as conn:
        _require(conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                 and not conn.execute("PRAGMA foreign_key_check").fetchone(), "snapshot_integrity_failed")
    for label, field in (("files", "files_path"), ("uploads_tmp", "uploads_path")):
        folder = _inside(root, auth.get(field), directory=True)
        _require(folder == output / label, "capture_storage_path_mismatch")
        tree = storage_tree(folder)
        entry = record.get("storage", {}).get(label, {})
        _require(entry.get("count") == len(tree[0]) and entry.get("inventory_sha256") == tree_digest(tree),
                 "capture_storage_mismatch")
    return {"status": "passed", "snapshot_integrity_verified": True, "storage_verified": True}


def _offline_source(auth: dict, root: Path) -> Path:
    # Never open the application's configured live location, even with a manifest.
    live = _configured_live_dir() / "officechat.db"
    value = auth.get("source_path")
    _require(isinstance(value, str) and Path(value).is_absolute(), "absolute_path_required")
    _require(os.path.normcase(os.path.abspath(value)) != os.path.normcase(str(live)), "configured_database_forbidden")
    source = _inside(root, value)
    _require(os.path.normcase(str(source)) != os.path.normcase(str(live)), "configured_database_forbidden")
    _require(source.stat().st_nlink == 1, "hardlinked_source_forbidden")
    _require(_readonly(source), "offline_copy_must_be_readonly")
    _require(not any(Path(str(source) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")),
             "sqlite_sidecar_present")
    expected = auth.get("source_sha256", "")
    _require(isinstance(expected, str) and bool(HEX.fullmatch(expected)) and _sha(source) == expected,
             "source_identity_mismatch")
    with source.open("rb") as stream:
        header = stream.read(20)
    _require(header[:16] == b"SQLite format 3\x00" and header[18:20] == b"\x01\x01",
             "standalone_sqlite_copy_required")
    return source


def _open_immutable(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    conn.execute("PRAGMA trusted_schema=OFF")
    return conn


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _migration_metadata(conn: sqlite3.Connection, tables: dict) -> dict:
    """Inspect the application's SQLite ledger without applying migrations."""
    if "xaciona_schema_migrations" not in tables:
        return {"status": "ledger_absent", "current_version": None}
    from app.database.backends.sqlite import SQLiteBackend
    from app.database.backends.sqlite_migrations import get_sqlite_migration_status
    from app.database.config import load_database_settings
    from app.database.errors import DatabaseMigrationError
    # The backend is only a registry collaborator here. No connection is opened.
    backend = SQLiteBackend(load_database_settings({"XACIONA_DB_BACKEND": "sqlite", "XACIONACHAT_DATA": str(ROOT)}))
    try:
        status = get_sqlite_migration_status(conn, backend)
    except (DatabaseMigrationError, sqlite3.DatabaseError, ValueError, TypeError):
        return {"status": "ledger_mismatch", "current_version": None}
    return {"status": "current" if status.is_up_to_date else "pending",
            "current_version": status.current_version, "pending_versions": [m.version for m in status.pending]}


def inspect_schema(conn: sqlite3.Connection) -> dict:
    """Inventory schema and counts without returning row values or SQL literals."""
    from tools.database_migration.pg10_rehearsal import SPECS, SCHEMA_LEDGER
    objects = conn.execute("SELECT type,name,sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name").fetchall()
    tables, definitions = {}, []
    for obj in objects:
        definitions.append((obj["type"], obj["name"], hashlib.sha256((obj["sql"] or "").encode()).hexdigest()))
        if obj["type"] != "table":
            continue
        name, quoted = obj["name"], _quoted(obj["name"])
        cols = [{k: row[k] for k in ("name", "type", "notnull", "pk", "hidden")}
                for row in conn.execute(f"PRAGMA table_xinfo({quoted})")]
        indexes = []
        for idx in conn.execute(f"PRAGMA index_list({quoted})"):
            indexes.append({"name": idx["name"], "unique": bool(idx["unique"]), "origin": idx["origin"],
                "partial": bool(idx["partial"]), "columns": [dict(r) for r in
                conn.execute(f"PRAGMA index_xinfo({_quoted(idx['name'])})")]})
        actual, mapped = {c["name"] for c in cols}, set(SPECS.get(name, ()))
        sql = (obj["sql"] or "").upper()
        constructs = [word for word in ("VIRTUAL TABLE", "WITHOUT ROWID", "STRICT", "AUTOINCREMENT",
                                         "COLLATE NOCASE", "GENERATED") if word in sql]
        tables[name] = {"rows": None if "VIRTUAL TABLE" in constructs else conn.execute(
            f"SELECT count(*) FROM {quoted}").fetchone()[0], "sqlite_specific": constructs,
            "columns": cols, "primary_key": [c["name"] for c in sorted(cols, key=lambda c: c["pk"]) if c["pk"]],
            "foreign_keys": [dict(r) for r in conn.execute(f"PRAGMA foreign_key_list({quoted})")],
            "indexes": indexes, "missing_mapped_columns": sorted(mapped - actual),
            "unmapped_columns": sorted(actual - mapped) if name in SPECS else []}
    integrity = [r[0] for r in conn.execute("PRAGMA integrity_check")] == ["ok"]
    fk_errors = sum(1 for _ in conn.execute("PRAGMA foreign_key_check"))
    unknown = sorted(set(tables) - set(SPECS) - {SCHEMA_LEDGER})
    missing = sorted(set(SPECS) - set(tables))
    signature = hashlib.sha256(json.dumps(definitions, separators=(",", ":")).encode()).hexdigest()
    return {"user_version": conn.execute("PRAGMA user_version").fetchone()[0],
        "schema_version": conn.execute("PRAGMA schema_version").fetchone()[0], "schema_sha256": signature,
        "migration_metadata": _migration_metadata(conn, tables),
        "integrity_ok": integrity, "foreign_key_violations": fk_errors, "tables": tables,
        "triggers": [o["name"] for o in objects if o["type"] == "trigger"],
        "views": [o["name"] for o in objects if o["type"] == "view"],
        "unclassified_tables": unknown, "missing_tables": missing}


def storage_inventory(conn: sqlite3.Connection, auth: dict, root: Path) -> dict:
    """Read only explicitly approved offline storage; never return identifiers or contents."""
    from tools.database_migration.pg6_files_polls import BLOB_ID_RE
    files = _inside(root, auth.get("files_path"), directory=True)
    uploads = _inside(root, auth.get("uploads_path"), directory=True)
    manifest = ROOT / "scripts/database/pg6_waived_file_payloads.json"
    waived = json.loads(manifest.read_text(encoding="utf-8"))
    hashes = waived.get("file_id_sha256", [])
    _require(waived.get("phase") == "PG-6.3" and waived.get("manifest_version") == 1
             and waived.get("identity_algorithm") == "sha256-utf8-file-id"
             and len(hashes) == len(set(hashes)) == 5
             and all(isinstance(h, str) and HEX.fullmatch(h) for h in hashes), "waiver_manifest_invalid")
    exceptions = set(waived["file_id_sha256"])
    counts = dict(files=0, uploads=0, historical_missing=0, unexpected_missing=0,
                  size_mismatch=0, unsafe_identifier=0, unreadable=0, bytes_verified=0,
                  orphan_entries=0)
    for table, folder, fields in (("files", files, "id,size"), ("uploads", uploads, "id,size,received")):
        for row in conn.execute(f"SELECT {fields} FROM {table} ORDER BY id"):
            counts[table] += 1
            ident = str(row["id"])
            if not BLOB_ID_RE.fullmatch(ident):
                counts["unsafe_identifier"] += 1
                continue
            candidate = folder / ident
            try:
                candidate.lstat()
            except FileNotFoundError:
                waived_id = table == "files" and hashlib.sha256(ident.encode()).hexdigest() in exceptions
                counts["historical_missing" if waived_id else "unexpected_missing"] += 1
                continue
            except OSError:
                counts["unreadable"] += 1
                continue
            try:
                candidate = _protect(candidate, root)
                size = candidate.stat().st_size
                expected = int(row["size"] if table == "files" else row["received"])
                if size != expected or expected < 0 or expected > int(row["size"]):
                    counts["size_mismatch"] += 1
                    continue
                _sha(candidate)  # Stream payloads to detect read failures.
                counts["bytes_verified"] += size
            except (OSError, IntakeError):
                counts["unreadable"] += 1
        for entry in folder.iterdir():
            if not BLOB_ID.fullmatch(entry.name) or not conn.execute(
                    f"SELECT 1 FROM {table} WHERE id=? LIMIT 1", (entry.name,)).fetchone():
                counts["orphan_entries"] += 1
    blocked = any(counts[k] for k in ("unexpected_missing", "size_mismatch", "unsafe_identifier", "unreadable", "orphan_entries"))
    return {"status": "blocked" if blocked else "passed", "counts": counts, "waiver_manifest_preserved": True}


def snapshot(authorization: Path, root: Path, output: Path) -> dict:
    auth = load_authorization(authorization, root, "snapshot")
    source = _offline_source(auth, root)
    _require(output.is_absolute() and output.parent.is_relative_to(root) and not output.exists(),
             "new_output_required")
    _protect(output.parent, root, directory=True)
    output.mkdir(exist_ok=False)
    _protect(output, root, directory=True)
    data = output / "source-data"
    data.mkdir()
    _protect(data, root, directory=True)
    dest = data / "officechat.db"
    fd = os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    _protect(dest, root)
    with closing(_open_immutable(source)) as src, closing(sqlite3.connect(dest)) as dst:
        _require(src.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "source_integrity_failed")
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")
        _require(dst.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                 and not dst.execute("PRAGMA foreign_key_check").fetchone(), "snapshot_integrity_failed")
    _require(_sha(source) == auth["source_sha256"], "source_changed")
    # Windows read-only file attribute only. No DACL is changed.
    os.chmod(dest, stat.S_IREAD)
    result = {"status": "passed", "source_sha256": auth["source_sha256"], "snapshot_sha256": _sha(dest),
              "offline_readonly": True, "approval_reference": auth["approval_reference"]}
    with (output / "snapshot.json").open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, sort_keys=True)
    return {"status": "passed", "snapshot_created": True}


def validate(authorization: Path, root: Path, output: Path) -> dict:
    auth = load_authorization(authorization, root, "validate")
    output = _protect(output, root, directory=True)
    snapshot_path = _verified_snapshot(auth, root, output)
    with closing(_open_immutable(snapshot_path)) as conn:
        schema = inspect_schema(conn)
        storage = (storage_inventory(conn, auth, root) if "storage_inventory" in auth["allowed_actions"]
                   else {"status": "not_authorized"})
    expected = auth.get("expected_schema_sha256")
    schema_matches = isinstance(expected, str) and bool(HEX.fullmatch(expected)) and expected == schema["schema_sha256"]
    mapping_ok = not schema["missing_tables"] and not schema["unclassified_tables"] and all(
        not (set(t["missing_mapped_columns"]) - ({"deleted_for_everyone"} if name == "messages" else set()))
        and not t["unmapped_columns"] and "VIRTUAL TABLE" not in t["sqlite_specific"]
        for name, t in schema["tables"].items())
    ready = (schema["integrity_ok"] and not schema["foreign_key_violations"] and mapping_ok
             and schema_matches and storage["status"] == "passed"
             and schema["migration_metadata"]["status"] == "current")
    result = {"status": "ready_for_owner_review" if ready else "review_required",
              "schema_matches_owner_reference": schema_matches, "mapping_complete": mapping_ok,
              "schema": schema, "storage": storage, "key_access_performed": False,
              "migration_executed": False, "application_version": "owner_review_required"}
    with (output / ("intake-validation-" + uuid.uuid4().hex + ".json")).open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, sort_keys=True)
    return {"status": result["status"], "migration_executed": False}


def _verified_snapshot(auth: dict, root: Path, output: Path) -> Path:
    record = _protect(output / "snapshot.json", root)
    path = _protect(output / "source-data" / "officechat.db", root)
    data = json.loads(record.read_text(encoding="utf-8"))
    _require(data.get("approval_reference") == auth["approval_reference"]
             and data.get("source_sha256") == auth.get("source_sha256")
             and data.get("snapshot_sha256") == _sha(path)
             and _readonly(path)
             and not any(Path(str(path) + s).exists() for s in ("-wal", "-shm", "-journal")),
             "snapshot_identity_mismatch")
    return path


def prepare_migration_copy(authorization: Path, root: Path, output: Path) -> dict:
    """Prepare the PG-5 compatibility column on a new copy, preserving the snapshot."""
    auth = load_authorization(authorization, root, "prepare_migration_copy")
    output = _protect(output, root, directory=True)
    source = _verified_snapshot(auth, root, output)
    directory = output / "migration-data"
    _require(not directory.exists(), "new_output_required")
    directory.mkdir()
    _protect(directory, root, directory=True)
    dest = directory / "officechat.db"
    from tools.database_migration.pg10_rehearsal import prepare_snapshot
    result = prepare_snapshot(source, dest)
    _require(result["status"] == "passed", "migration_copy_integrity_failed")
    _protect(dest, root)
    os.chmod(dest, stat.S_IREAD)
    record = {"status": "passed", "source_snapshot_sha256": _sha(source),
              "migration_copy_sha256": _sha(dest), "transformations": result["transformations"]}
    with (output / "migration-copy.json").open("x", encoding="utf-8") as stream:
        json.dump(record, stream, indent=2, sort_keys=True)
    return {"status": "passed", "migration_copy_created": True}


@contextmanager
def _readonly_target(auth: dict, root: Path):
    target = auth.get("target", {})
    _require(isinstance(target, dict), "disposable_target_required")
    from tools.database_migration.pg10_rehearsal import validate_target
    host, port, database = target.get("host"), target.get("port"), target.get("database")
    _require(target.get("disposable_attested") is True and host == "127.0.0.1"
             and type(port) is int and isinstance(target.get("system_identifier"), str)
             and target["system_identifier"].isdecimal(), "disposable_target_required")
    validate_target(host, port, database or "")
    cert = _inside(root, target.get("ca_certificate"))
    _require(_sha(cert) == target.get("ca_sha256"), "ca_identity_mismatch")
    password = os.environ.get("XACIONA_REPRESENTATIVE_MIGRATOR_PASSWORD")
    _require(bool(password), "approved_migrator_credential_required")
    _require(not any(k.upper().startswith("PG") and v for k, v in os.environ.items()),
             "inherited_libpq_configuration_forbidden")
    import psycopg
    from psycopg.rows import dict_row
    with psycopg.connect(host=host, hostaddr=host, port=port, dbname=database, user="xaciona_migrator",
            password=password, sslmode="verify-full", gssencmode="disable", sslrootcert=str(cert), connect_timeout=10,
            options="-c default_transaction_read_only=on", row_factory=dict_row) as conn:
        identity = conn.execute("SELECT current_database() AS db,session_user AS role,"
            "host(inet_server_addr()) AS host,inet_server_port() AS port,"
            "(SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()) AS tls,"
            "(SELECT system_identifier::text FROM pg_control_system()) AS system_id,"
            "current_setting('transaction_read_only') AS read_only,"
            "current_setting('server_version_num')::int AS version").fetchone()
        _require(identity["db"] == database and identity["role"] == "xaciona_migrator"
                 and identity["host"] == host and identity["port"] == port and identity["tls"] is True
                 and identity["system_id"] == target["system_identifier"] and identity["read_only"] == "on"
                 and 180000 <= identity["version"] < 190000, "target_identity_mismatch")
        conn.rollback()
        try:
            yield conn
        finally:
            conn.rollback()


def target_preflight(authorization: Path, root: Path, output: Path) -> dict:
    """Inspect an empty, pre-provisioned disposable target without changing it."""
    auth = load_authorization(authorization, root, "target_preflight")
    output = _protect(output, root, directory=True)
    _verified_snapshot(auth, root, output)
    from tools.database_migration.pg10_rehearsal import inspect_target
    with _readonly_target(auth, root) as conn:
        target = auth["target"]
        # PG-7's established rehearsal starts at the accepted 0001/0002 boundary.
        result = inspect_target(conn, target["host"], target["port"], target["database"],
                                require_empty=True, migration_limit=2)
    result["scope"] = "read_only_target_preflight"
    with (output / ("target-preflight-" + uuid.uuid4().hex + ".json")).open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, sort_keys=True)
    return {"status": result["status"], "scope": result["scope"]}


def reconcile_target(authorization: Path, root: Path, output: Path, pg4_report: Path) -> dict:
    """Read-only comparison to an explicitly identified disposable PostgreSQL target."""
    auth = load_authorization(authorization, root, "reconcile")
    output = _protect(output, root, directory=True)
    source = _verified_snapshot(auth, root, output)
    copy_record = json.loads(_protect(output / "migration-copy.json", root).read_text(encoding="utf-8"))
    migration_source = _protect(output / "migration-data" / "officechat.db", root)
    _require(copy_record.get("source_snapshot_sha256") == _sha(source)
             and copy_record.get("migration_copy_sha256") == _sha(migration_source)
             and _readonly(migration_source), "migration_copy_identity_mismatch")
    report = json.loads(_protect(pg4_report, root).read_text(encoding="utf-8"))
    cutoff = report.get("integrity_reference", {}).get("snapshot_cutoff_epoch")
    _require(report.get("phase") == "PG-4.3-4.6" and report.get("mode") == "apply"
             and report.get("status") == "passed" and report.get("target", {}).get("database") == auth.get("target", {}).get("database")
             and type(cutoff) is int and cutoff >= 0, "pg4_cutoff_report_required")
    from tools.database_migration.pg10_rehearsal import reconcile, open_source
    with _readonly_target(auth, root) as conn:
        conn.execute("SET LOCAL ROLE xaciona_owner")
        conn.execute("SET LOCAL search_path TO xaciona, pg_catalog")
        with closing(open_source(migration_source)) as src:
            result = reconcile(src, conn, session_cutoff=cutoff)
    result["scope"] = "read_only_row_reconciliation"
    result["cryptographic_acceptance"] = "requires_pg7_verification"
    result["payload_acceptance"] = "requires_pg6_verification"
    with (output / ("row-reconciliation-" + uuid.uuid4().hex + ".json")).open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, sort_keys=True)
    return {"status": result["status"], "scope": result["scope"]}


def recovery_inventory(authorization: Path, root: Path, output: Path) -> dict:
    """Check a protected recovery set without opening keys or restoring anything."""
    auth = load_authorization(authorization, root, "recovery_inventory")
    output = _protect(output, root, directory=True)
    recovery = auth.get("recovery", {})
    _require(isinstance(recovery, dict), "recovery_manifest_required")
    destination = _inside(root, auth.get("recovery_directory"), directory=True)
    _require(destination != root, "protected_recovery_destination_required")

    def recovery_path(field: str, *, directory: bool = False) -> Path:
        value = recovery.get(field)
        _require(isinstance(value, str) and Path(value).is_absolute()
                 and Path(os.path.abspath(value)).is_relative_to(destination),
                 "recovery_destination_mismatch")
        return _inside(root, value, directory=directory)

    refs = ("key_reference", "configuration_reference", "pairing_reference")
    _require(all(isinstance(recovery.get(k), str) and recovery[k].strip() for k in refs),
             "recovery_references_required")
    expected = recovery.get("dump_sha256")
    _require(isinstance(expected, str) and bool(HEX.fullmatch(expected)), "dump_checksum_required")
    from tools.database_migration.pg10_rehearsal import inventory_custom_backup
    dump = inventory_custom_backup(recovery_path("dump_path"), expected)
    _require(dump["status"] == "passed", "dump_checksum_mismatch")
    storage = {}
    for label in ("files", "uploads"):
        folder = recovery_path(label + "_path", directory=True)
        expected_digest = recovery.get(label + "_sha256")
        _require(isinstance(expected_digest, str) and bool(HEX.fullmatch(expected_digest)),
                 "storage_checksum_required")
        digest, count, size = hashlib.sha256(), 0, 0
        pending = [folder]
        entries = []
        while pending:
            parent = pending.pop()
            for entry in parent.iterdir():
                _plain_path(entry)
                if entry.is_dir():
                    _protect(entry, root, directory=True)
                    pending.append(entry)
                else:
                    entry = _protect(entry, root)
                    entries.append((entry.relative_to(folder).as_posix(), entry))
        for relative, entry in sorted(entries):
            length = entry.stat().st_size
            digest.update(json.dumps((relative, length, _sha(entry)), ensure_ascii=True,
                                     separators=(",", ":")).encode("ascii") + b"\n")
            count += 1
            size += length
        _require(digest.hexdigest() == expected_digest, "storage_checksum_mismatch")
        storage[label] = {"entries": count, "bytes": size, "checksum_verified": True}
    result = {"status": "inventory_only", "dump_checksum_verified": True, "storage": storage,
              "key_reference_present": True, "keys_accessed": False, "restore_verified": False,
              "application_verified": False, "pairing_requires_runtime_verification": True}
    with (output / ("recovery-inventory-" + uuid.uuid4().hex + ".json")).open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, sort_keys=True)
    return {"status": result["status"], "restore_verified": False}
