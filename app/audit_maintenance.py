"""Audit retention and middleware-rejection helpers.

The cryptographic primitives and event writer remain owned by ``app.audit``;
this module separates operational maintenance from the core audit chain.
"""
from __future__ import annotations

import hashlib
import hmac
import time

from .audit import (
    AUDIT_RETENTION_SECONDS,
    _canonical,
    _checkpoint_payload,
    _legacy_digest,
    _normalize_source_hint,
    _postgresql_backend_active,
    _read_key,
    _state_mac,
    verify_chain,
    write_event,
)


def archive_expired_events(conn, timestamp: int | None = None) -> int:
    """Verify first, sign a retention checkpoint, then prune only an expired event prefix."""
    now = int(timestamp if timestamp is not None else time.time())
    verification = verify_chain(conn)
    if verification.get("status") != "verified":
        raise RuntimeError("Audit retention was skipped because integrity verification did not pass")
    cutoff = now - AUDIT_RETENTION_SECONDS
    rows = conn.execute("SELECT id,created_at,event_hash FROM security_audit_events ORDER BY id").fetchall()
    expired_prefix = []
    for row in rows:
        if int(row["created_at"]) >= cutoff:
            break
        expired_prefix.append(row)
    if not expired_prefix:
        return 0

    latest_checkpoint = conn.execute("SELECT * FROM security_audit_checkpoints ORDER BY id DESC LIMIT 1").fetchone()
    last_expired_id = int(expired_prefix[-1]["id"])
    checkpoint_event_id = last_expired_id
    if latest_checkpoint["kind"] == "layer6_migration_baseline" and last_expired_id <= int(latest_checkpoint["last_event_id"]):
        # The legacy prefix is protected by one aggregate migration digest. Do not
        # prune only part of it: keep the whole prefix until every baseline row has
        # crossed retention, then checkpoint and remove that prefix together.
        remaining_newer_legacy = conn.execute(
            "SELECT 1 FROM security_audit_events WHERE id<=? AND created_at>=? LIMIT 1",
            (int(latest_checkpoint["last_event_id"]), cutoff),
        ).fetchone()
        if remaining_newer_legacy:
            return 0
        checkpoint_event_id = int(latest_checkpoint["last_event_id"])
        chain_head = str(latest_checkpoint["chain_head"])
    else:
        expired_tail = conn.execute("SELECT event_hash FROM security_audit_events WHERE id=?", (last_expired_id,)).fetchone()
        if not expired_tail or not expired_tail["event_hash"]:
            raise RuntimeError("Cannot checkpoint an expired audit prefix with an unchained tail event")
        chain_head = str(expired_tail["event_hash"])

    key = _read_key()
    previous_checkpoint_hash = str(latest_checkpoint["checkpoint_hash"])
    if _postgresql_backend_active():
        checkpoint_id_row = conn.execute("SELECT xaciona.pg7_next_audit_checkpoint_id() AS checkpoint_id").fetchone()
        checkpoint_id = int(checkpoint_id_row["checkpoint_id"] if hasattr(checkpoint_id_row, "keys") else checkpoint_id_row[0])
        payload = _checkpoint_payload(
            checkpoint_id=checkpoint_id, created_at=now, kind="retention", last_event_id=checkpoint_event_id,
            chain_head=chain_head, legacy_digest=None, previous_checkpoint_hash=previous_checkpoint_hash,
        )
        checkpoint_mac = hmac.new(key, b"xaciona-audit-checkpoint-v1\0" + _canonical(payload), hashlib.sha256).hexdigest()
        deleted = conn.execute(
            "SELECT xaciona.pg7_archive_audit_prefix(?,?,?,?,?,?,?,?) AS deleted_count",
            (now, checkpoint_id, checkpoint_event_id, chain_head, None, previous_checkpoint_hash, checkpoint_mac, last_expired_id),
        ).fetchone()
        return int(deleted["deleted_count"] if hasattr(deleted, "keys") else deleted[0])
    cursor = conn.execute(
        "INSERT INTO security_audit_checkpoints (created_at,kind,last_event_id,chain_head,legacy_digest,previous_checkpoint_hash,checkpoint_hash) "
        "VALUES (?,?,?,?,?,?,?) RETURNING id",
        (now, "retention", checkpoint_event_id, chain_head, None, previous_checkpoint_hash, ""),
    )
    checkpoint_id = int(cursor.lastrowid)
    payload = _checkpoint_payload(
        checkpoint_id=checkpoint_id, created_at=now, kind="retention", last_event_id=checkpoint_event_id,
        chain_head=chain_head, legacy_digest=None, previous_checkpoint_hash=previous_checkpoint_hash,
    )
    checkpoint_mac = hmac.new(key, b"xaciona-audit-checkpoint-v1\0" + _canonical(payload), hashlib.sha256).hexdigest()
    conn.execute("UPDATE security_audit_checkpoints SET checkpoint_hash=? WHERE id=?", (checkpoint_mac, checkpoint_id))
    conn.execute("DELETE FROM security_audit_events WHERE id<=?", (last_expired_id,))
    return len(expired_prefix)


def record_standalone_event(*, event_type: str, result: str, source_hint: str = "local/unknown",
                            metadata: dict | None = None, severity: str | None = None) -> None:
    """Best-effort audit helper for ASGI middleware rejection paths."""
    from .db import db
    value = _normalize_source_hint(source_hint)
    with db() as conn:
        recent = conn.execute(
            "SELECT 1 FROM security_audit_events WHERE event_type=? AND source_hint=? AND result=? AND created_at>=? LIMIT 1",
            (event_type, value, result, int(time.time()) - 60),
        ).fetchone()
        if recent:
            return
        write_event(conn, event_type=event_type, result=result, source_hint=value,
                    metadata=metadata, severity=severity)
