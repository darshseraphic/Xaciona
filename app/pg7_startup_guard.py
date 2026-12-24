"""Fail-closed startup guard for PostgreSQL PG-7 staging data directories."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import stat
from pathlib import Path
from typing import Any

DESCRIPTOR_NAME = ".xaciona-pg7-staging"
PENDING_NAME = ".xaciona-pg7-audit-chain-import-pending"
READY_NAME = ".xaciona-pg7-audit-chain-ready"
AUDIT_KEY_NAME = "audit.key"


def _regular_file(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise RuntimeError("XACIONA PG-7 staging startup guard contains an unsafe marker path.")
    if os.name == "nt" and getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
        raise RuntimeError("XACIONA PG-7 staging startup guard marker is a reparse point.")
    return True


def _read_audit_key(data_dir: Path) -> bytes:
    path = data_dir / AUDIT_KEY_NAME
    if not _regular_file(path):
        raise RuntimeError("XACIONA PG-7 staging audit key is missing; refusing application startup.")
    try:
        key = path.read_bytes()
    except OSError as exc:
        raise RuntimeError("XACIONA PG-7 staging audit key cannot be read; refusing application startup.") from exc
    if len(key) != 32:
        raise RuntimeError("XACIONA PG-7 staging audit key has an invalid format; refusing application startup.")
    return key


def _unsigned_ready_payload(target_database: str) -> dict[str, Any]:
    return {
        "format_version": 1,
        "phase": "PG-7.5",
        "status": "verified",
        "target_database": target_database,
        "audit_chain_status": "verified",
    }


def _canonical_json(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _ready_signature(target_database: str, audit_key: bytes) -> str:
    if not isinstance(audit_key, bytes) or len(audit_key) != 32:
        raise ValueError("The PG-7.5 ready marker requires the original 32-byte audit key.")
    payload = _unsigned_ready_payload(target_database)
    message = b"xaciona-pg7-startup-ready-v1\0" + _canonical_json(payload)
    return hmac.new(audit_key, message, hashlib.sha256).hexdigest()


def assert_pg7_audit_chain_ready(core_module) -> None:
    """Block PostgreSQL staging startup until PG-7.5 signs verified chain evidence.

    Production SQLite startup is unaffected. The staging descriptor opts this
    data directory into the fail-closed guard. The ready marker is authenticated
    with the original 32-byte audit key; its presence alone is insufficient.
    """
    backend = core_module.get_database_backend()
    if getattr(backend, "name", "") != "postgresql":
        return
    data_dir = Path(core_module.DATA_DIR).resolve()
    descriptor = data_dir / DESCRIPTOR_NAME
    ready = data_dir / READY_NAME
    pending = data_dir / PENDING_NAME
    descriptor_present = _regular_file(descriptor)
    pending_present = _regular_file(pending)
    ready_present = _regular_file(ready)
    if not descriptor_present:
        if pending_present or ready_present:
            raise RuntimeError("XACIONA PG-7 staging markers are incomplete; refusing application startup.")
        return
    try:
        descriptor_data = json.loads(descriptor.read_text(encoding="utf-8"))
    except Exception as exc:
        raise RuntimeError("XACIONA PG-7 staging descriptor is invalid; refusing application startup.") from exc
    if (not isinstance(descriptor_data, dict)
            or descriptor_data.get("format_version") != 1
            or descriptor_data.get("managed_by") != "PG-7.2-key-provisioning"
            or not isinstance(descriptor_data.get("target_database"), str)
            or not descriptor_data.get("target_database")):
        raise RuntimeError("XACIONA PG-7 staging descriptor is unsupported; refusing application startup.")
    if not ready_present:
        raise RuntimeError(
            "XACIONA PostgreSQL startup is blocked: the original audit history has not yet been imported "
            "and verified by PG-7.5. The audit chain must not be initialized over an empty staging target."
        )
    try:
        ready_data = json.loads(ready.read_text(encoding="utf-8"))
    except Exception as exc:
        raise RuntimeError("XACIONA PG-7 audit-ready marker is invalid; refusing application startup.") from exc
    target_database = descriptor_data["target_database"]
    unsigned = _unsigned_ready_payload(target_database)
    if not isinstance(ready_data, dict):
        raise RuntimeError("XACIONA PG-7 audit-ready marker is malformed; refusing application startup.")
    if any(ready_data.get(key) != value for key, value in unsigned.items()):
        raise RuntimeError("XACIONA PG-7 audit-ready marker does not match this staging database.")
    signature = ready_data.get("signature")
    if not isinstance(signature, str) or len(signature) != 64:
        raise RuntimeError("XACIONA PG-7 audit-ready marker signature is missing or malformed.")
    try:
        key = _read_audit_key(data_dir)
        expected_signature = _ready_signature(target_database, key)
    except Exception as exc:
        raise RuntimeError("XACIONA PG-7 audit-ready marker could not be authenticated.") from exc
    if not hmac.compare_digest(signature, expected_signature):
        raise RuntimeError("XACIONA PG-7 audit-ready marker authentication failed; refusing application startup.")
    # The pending marker may remain for forensic traceability. Only the
    # authenticated ready marker releases the guard.
    if pending_present:
        return


def release_marker_payload(*, target_database: str, verification_report: dict, audit_key: bytes) -> bytes:
    """Build an authenticated ready marker from accepted PG-7.5 VerifyOnly evidence."""
    if (verification_report.get("phase") != "PG-7.5"
            or verification_report.get("mode") not in {"verify_only", "verify"}
            or verification_report.get("status") != "passed"
            or verification_report.get("target", {}).get("database") != target_database
            or verification_report.get("audit_chain", {}).get("status") != "verified"
            or verification_report.get("sqlite_source_modified") is not False
            or verification_report.get("production_cutover_authorized") is not False):
        raise ValueError("PG-7.5 verification report is not accepted for staging startup release.")
    payload = _unsigned_ready_payload(target_database)
    payload["signature"] = _ready_signature(target_database, audit_key)
    return (_canonical_json(payload) + b"\n")


__all__ = [
    "DESCRIPTOR_NAME", "PENDING_NAME", "READY_NAME", "AUDIT_KEY_NAME",
    "assert_pg7_audit_chain_ready", "release_marker_payload",
]
