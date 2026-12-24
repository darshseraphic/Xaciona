from __future__ import annotations

import csv
import io
import json
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import Response

from .. import main as core

router = APIRouter()


def _record_admin_read(conn, request: core.Request, admin: dict, *, event_type: str,
                       action_scope: str, metadata: dict | None = None) -> None:
    """Record sensitive audit-console reads without flooding the trail on refresh."""
    actor_id = int(admin["id"])
    recent = conn.execute(
        "SELECT 1 FROM security_audit_events WHERE actor_id_snapshot=? AND event_type=? AND created_at>=? LIMIT 1",
        (actor_id, event_type, core.now() - 60),
    ).fetchone()
    if recent:
        return
    try:
        core._audit_security_event(
            conn, request, event_type=event_type, result="success", actor_user_id=actor_id,
            action_scope=action_scope, metadata=metadata or {},
        )
    except Exception:
        # Reading audit records must remain available during an integrity incident;
        # the failed logging attempt is surfaced in the server log instead.
        core.logger.exception("Could not record security audit console access (%s)", event_type)


def _filters(*, severity: str | None, event_type: str | None, result: str | None,
             actor_user_id: int | None, target_user_id: int | None,
             start: int | None, end: int | None, search: str | None) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    values: list[Any] = []
    if severity:
        if severity not in core.AUDIT_SEVERITIES:
            raise core.HTTPException(422, "Unsupported audit severity")
        clauses.append("severity=?")
        values.append(severity)
    if event_type:
        clauses.append("event_type=?")
        values.append(event_type[:120])
    if result:
        if result not in {"success", "failure", "denied", "revoked"}:
            raise core.HTTPException(422, "Unsupported audit result")
        clauses.append("result=?")
        values.append(result)
    if actor_user_id is not None:
        clauses.append("actor_id_snapshot=?")
        values.append(actor_user_id)
    if target_user_id is not None:
        clauses.append("target_id_snapshot=?")
        values.append(target_user_id)
    if start is not None:
        clauses.append("created_at>=?")
        values.append(start)
    if end is not None:
        clauses.append("created_at<=?")
        values.append(end)
    if search:
        token = search[:100].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{token}%"
        if core.get_database_backend().name == "postgresql":
            # SQLite's built-in LIKE folds ASCII letters only. PostgreSQL ILIKE
            # can apply broader locale/Unicode case folding, so use translate()
            # to preserve the existing audit-search behavior exactly for ASCII
            # case handling while retaining wildcard/ESCAPE semantics.
            ascii_fold = (
                "translate({0}, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz') "
                'COLLATE "C" LIKE '
                "translate(?, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz') "
                "COLLATE \"C\" ESCAPE E'\\\\'"
            )
            clauses.append("(" + " OR ".join(
                ascii_fold.format(column)
                for column in ("event_type", "action_scope", "actor_username", "target_username", "source_hint")
            ) + ")")
        else:
            clauses.append("(event_type LIKE ? ESCAPE '\\' OR action_scope LIKE ? ESCAPE '\\' OR actor_username LIKE ? ESCAPE '\\' OR target_username LIKE ? ESCAPE '\\' OR source_hint LIKE ? ESCAPE '\\')")
        values.extend([pattern] * 5)
    return (" WHERE " + " AND ".join(clauses) if clauses else ""), values


def _event_dict(row) -> dict[str, Any]:
    try:
        metadata = json.loads(row["metadata_json"] or "{}")
        if not isinstance(metadata, dict):
            metadata = {}
    except (TypeError, ValueError):
        metadata = {"_invalid_metadata": True}
    return {
        "id": int(row["id"]),
        "created_at": int(row["created_at"]),
        "actor_user_id": row["actor_id_snapshot"],
        "actor_username": row["actor_username"],
        "target_user_id": row["target_id_snapshot"],
        "target_username": row["target_username"],
        "event_type": str(row["event_type"]),
        "action_scope": str(row["action_scope"] or ""),
        "result": str(row["result"]),
        "severity": str(row["severity"] or "informational"),
        "source_hint": str(row["source_hint"] or "unknown"),
        "correlation_id": row["correlation_id"],
        "session_fingerprint": row["session_fingerprint"],
        "resource_type": row["resource_type"],
        "resource_id": row["resource_id"],
        "reason_code": row["reason_code"],
        "metadata": metadata,
        "integrity_protected": bool(row["event_hash"]),
    }


def _query_events(conn, where: str, values: list[Any], *, limit: int, offset: int = 0):
    total = int(conn.execute("SELECT COUNT(*) FROM security_audit_events" + where, values).fetchone()[0])
    rows = conn.execute(
        "SELECT * FROM security_audit_events" + where + " ORDER BY id DESC LIMIT ? OFFSET ?",
        [*values, limit, offset],
    ).fetchall()
    return total, [_event_dict(row) for row in rows]


@router.get("/api/admin/security/audit")
def list_security_audit_events(
    request: core.Request, response: core.Response,
    severity: str | None = None,
    event_type: str | None = None,
    result: str | None = None,
    actor_user_id: int | None = Query(default=None, ge=1),
    target_user_id: int | None = Query(default=None, ge=1),
    start: int | None = Query(default=None, ge=0),
    end: int | None = Query(default=None, ge=0),
    search: str | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=100000),
    admin: dict = core.Depends(core.admin_user),
):
    if start is not None and end is not None and start > end:
        raise core.HTTPException(422, "The start time must not be later than the end time")
    where, values = _filters(
        severity=severity, event_type=event_type, result=result,
        actor_user_id=actor_user_id, target_user_id=target_user_id,
        start=start, end=end, search=search,
    )
    with core.db() as conn:
        total, events = _query_events(conn, where, values, limit=limit, offset=offset)
        counts = {
            str(row["severity"]): int(row["total"])
            for row in conn.execute(
                "SELECT severity,COUNT(*) AS total FROM security_audit_events GROUP BY severity"
            ).fetchall()
        }
        open_alerts = int(conn.execute("SELECT COUNT(*) FROM security_audit_alerts WHERE status='open'").fetchone()[0])
        _record_admin_read(
            conn, request, admin, event_type="audit_events_viewed",
            action_scope="admin.security.audit.view",
            metadata={"limit": limit, "offset": offset, "filtered": bool(severity or event_type or result or actor_user_id or target_user_id or start or end or search)},
        )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return {
        "events": events, "total": total, "limit": limit, "offset": offset,
        "severity_counts": counts, "open_alerts": open_alerts,
    }


@router.get("/api/admin/security/audit/integrity")
def security_audit_integrity(request: core.Request, response: core.Response, admin: dict = core.Depends(core.admin_user)):
    with core.db() as conn:
        verification = core.verify_chain(conn)
        last_event = conn.execute(
            "SELECT id,created_at FROM security_audit_events ORDER BY id DESC LIMIT 1"
        ).fetchone()
        checkpoint_count = int(conn.execute("SELECT COUNT(*) FROM security_audit_checkpoints").fetchone()[0])
        if verification.get("status") != "verified":
            reason = str(verification.get("reason", "unknown"))[:96]
            exists = conn.execute(
                "SELECT 1 FROM security_audit_alerts WHERE status='open' AND title=? LIMIT 1",
                (f"Audit integrity verification failed: {reason}",),
            ).fetchone()
            if not exists:
                title = f"Audit integrity verification failed: {reason}"
                details = json.dumps({"reason": reason}, separators=(",", ":"))
                if core.get_database_backend().name == "postgresql":
                    conn.execute("SELECT xaciona.pg7_record_audit_integrity_alert(?,?,?)", (core.now(), title, details))
                else:
                    conn.execute(
                        "INSERT INTO security_audit_alerts (created_at,severity,title,event_id,status,details_json) "
                        "VALUES (?, 'critical', ?, NULL, 'open', ?)",
                        (core.now(), title, details),
                    )
        if verification.get("status") == "verified":
            _record_admin_read(
                conn, request, admin, event_type="audit_integrity_checked",
                action_scope="admin.security.audit.integrity.verify",
                metadata={"checked_events": int(verification.get("checked_events", 0))},
            )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return {
        **verification,
        "checkpoint_count": checkpoint_count,
        "latest_event_at": int(last_event["created_at"]) if last_event else None,
        "retention_days": 365,
        "key_file": "data/audit.key",
    }


@router.get("/api/admin/security/audit/alerts")
def list_security_audit_alerts(
    request: core.Request, response: core.Response,
    status: str = "open",
    limit: int = Query(default=50, ge=1, le=100),
    admin: dict = core.Depends(core.admin_user),
):
    if status not in {"open", "acknowledged", "all"}:
        raise core.HTTPException(422, "Unsupported alert status")
    where = "" if status == "all" else "WHERE a.status=?"
    values: list[Any] = [] if status == "all" else [status]
    with core.db() as conn:
        rows = conn.execute(
            "SELECT a.*,e.event_type,e.actor_username,e.target_username FROM security_audit_alerts a "
            "LEFT JOIN security_audit_events e ON e.id=a.event_id " + where + " ORDER BY a.id DESC LIMIT ?",
            [*values, limit],
        ).fetchall()
        _record_admin_read(
            conn, request, admin, event_type="audit_alerts_viewed",
            action_scope="admin.security.audit.alerts.view", metadata={"status_filter": status, "limit": limit},
        )
    response.headers["Cache-Control"] = "no-store"
    return [{
        "id": int(row["id"]), "created_at": int(row["created_at"]),
        "severity": row["severity"], "title": row["title"], "event_id": row["event_id"],
        "event_type": row["event_type"], "actor_username": row["actor_username"],
        "target_username": row["target_username"], "status": row["status"],
        "acknowledged_at": row["acknowledged_at"],
    } for row in rows]


@router.post("/api/admin/security/audit/alerts/{alert_id}/acknowledge")
def acknowledge_security_audit_alert(
    alert_id: int, request: core.Request,
    admin: dict = core.Depends(core.admin_user),
):
    with core.db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT id,status FROM security_audit_alerts WHERE id=?", (alert_id,)).fetchone()
        if not row:
            raise core.HTTPException(404, "Security alert not found")
        if row["status"] == "open":
            if core.get_database_backend().name == "postgresql":
                updated = conn.execute(
                    "SELECT xaciona.pg7_ack_audit_alert(?,?,?) AS acknowledged",
                    (alert_id, core.now(), int(admin["id"])),
                ).fetchone()
                if not bool(updated["acknowledged"] if hasattr(updated, "keys") else updated[0]):
                    raise core.HTTPException(409, "Security alert state changed; refresh and retry")
            else:
                conn.execute(
                    "UPDATE security_audit_alerts SET status='acknowledged',acknowledged_at=?,acknowledged_by_user_id=? WHERE id=? AND status='open'",
                    (core.now(), admin["id"], alert_id),
                )
            core._audit_security_event(
                conn, request, event_type="audit_alert_acknowledged", result="success",
                actor_user_id=int(admin["id"]), action_scope="admin.security.audit.alert.acknowledge",
                metadata={"alert_id": alert_id},
            )
    return {"ok": True, "status": "acknowledged"}


@router.get("/api/admin/security/audit/export")
def export_security_audit_events(
    request: core.Request,
    format: str = "csv",
    limit: int = Query(default=5000, ge=1, le=5000),
    admin: dict = core.Depends(core.admin_user),
):
    if format not in {"csv", "json"}:
        raise core.HTTPException(422, "Export format must be csv or json")
    with core.db() as conn:
        total, events = _query_events(conn, "", [], limit=limit, offset=0)
        core._audit_security_event(
            conn, request, event_type="audit_export_generated", result="success",
            actor_user_id=int(admin["id"]), action_scope="admin.security.audit.export",
            metadata={"format": format, "exported_rows": len(events), "total_rows": total, "truncated": total > len(events)},
        )
    filename = f"xaciona-security-audit-{core.now()}.{format}"
    if format == "json":
        body = json.dumps({"generated_at": core.now(), "exported_rows": len(events), "total_rows": total,
                           "truncated": total > len(events), "events": events}, ensure_ascii=False, indent=2)
        media_type = "application/json; charset=utf-8"
    else:
        output = io.StringIO(newline="")
        writer = csv.DictWriter(output, fieldnames=[
            "id", "created_at", "severity", "event_type", "result", "actor_user_id", "actor_username",
            "target_user_id", "target_username", "action_scope", "source_hint", "correlation_id",
            "session_fingerprint", "resource_type", "resource_id", "reason_code", "metadata", "integrity_protected",
        ])
        writer.writeheader()
        for event in events:
            csv_event = dict(event)
            csv_event["metadata"] = json.dumps(event.get("metadata", {}), ensure_ascii=False, sort_keys=True)
            writer.writerow(csv_event)
        body = output.getvalue()
        media_type = "text/csv; charset=utf-8"
    return Response(
        content=body, media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store", "Pragma": "no-cache"},
    )


@router.get("/api/me/security/activity")
def my_security_activity(
    response: core.Response,
    limit: int = Query(default=30, ge=1, le=50),
    user: dict = core.Depends(core.current_user),
):
    """Show only events where the signed-in account is actor or target."""
    with core.db() as conn:
        rows = conn.execute(
            "SELECT * FROM security_audit_events WHERE actor_user_id=? OR target_user_id=? ORDER BY id DESC LIMIT ?",
            (int(user["id"]), int(user["id"]), limit),
        ).fetchall()
    response.headers["Cache-Control"] = "no-store"
    return [_event_dict(row) for row in rows]
