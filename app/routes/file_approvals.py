from __future__ import annotations

from fastapi import APIRouter

from .. import main as core
from ..file_policy import clean_upload_filename, evaluate_upload_policy

router = APIRouter()
REQUEST_TTL_SECONDS = 24 * 60 * 60
APPROVED_UPLOAD_TTL_SECONDS = 15 * 60


class UploadPreflightIn(core.BaseModel):
    model_config = {"extra": "forbid"}
    group_id: int = core.Field(ge=1)
    name: str = core.Field(min_length=1, max_length=500)
    size: int = core.Field(ge=0)
    declared_mime: str = core.Field(default="", max_length=160)


class ApprovalDecisionIn(core.BaseModel):
    model_config = {"extra": "forbid"}
    decision: str
    note: str = core.Field(default="", max_length=200)


def _check_upload_destination(conn, group_id: int, user: dict) -> None:
    group, role = core.require_member(conn, group_id, user)
    if group["kind"] == "dm" and any(
        core.is_blocked_between(conn, user["id"], peer_id)
        for peer_id in core.member_ids(conn, group_id) if peer_id != user["id"]
    ):
        raise core.HTTPException(403, "This direct conversation is unavailable")
    if not core.can_post(group, role, user):
        raise core.HTTPException(403, "You can't share files in this group")


def _expire_requests(conn, timestamp: int) -> None:
    conn.execute(
        "UPDATE file_upload_approval_requests SET status='expired' "
        "WHERE status='pending' AND request_expires_at<=?",
        (timestamp,),
    )
    conn.execute(
        "UPDATE file_upload_approval_requests SET status='expired' "
        "WHERE status='approved' AND upload_expires_at IS NOT NULL AND upload_expires_at<=? AND consumed_at IS NULL",
        (timestamp,),
    )


def _request_dict(row) -> dict:
    return {
        "id": str(row["id"]),
        "user_id": int(row["user_id"]),
        "username": str(row["username"]),
        "display_name": str(row["display_name"] or row["username"]),
        "group_id": int(row["group_id"]),
        "group_name": str(row["group_name"]),
        "name": str(row["name"]),
        "size": int(row["size"]),
        "extension": str(row["extension"]),
        "declared_mime": str(row["declared_mime"] or ""),
        "reason_code": str(row["reason_code"]),
        "reason": str(row["reason"]),
        "status": str(row["status"]),
        "created_at": int(row["created_at"]),
        "request_expires_at": int(row["request_expires_at"]),
    }


@router.post("/api/uploads/preflight")
def upload_preflight(body: UploadPreflightIn, request: core.Request,
                     user: dict = core.Depends(core.current_user)):
    """Apply the filename policy before the browser transfers any file bytes."""
    core._request_budget_or_429(
        "file_upload_preflight", str(user["id"]), 30, 300, core._request_ip(request),
    )
    if body.size > core.MAX_FILE_BYTES:
        raise core.HTTPException(413, f"A single file cannot exceed {core.MAX_FILE_BYTES // 1024**3} GB")
    name = clean_upload_filename(body.name)
    policy = evaluate_upload_policy(name)
    with core.db() as conn:
        _check_upload_destination(conn, body.group_id, user)
        if not policy["requires_approval"]:
            return {
                "decision": "allowed",
                "extension": policy["extension"],
                "reason": policy["reason"],
            }
        core._request_budget_or_429(
            "file_upload_approval_request", str(user["id"]), 8, 3600, core._request_ip(request),
            "Too many restricted file approval requests. Try again later.",
        )
        timestamp = core.now()
        conn.execute("BEGIN IMMEDIATE")
        _expire_requests(conn, timestamp)
        existing = conn.execute(
            "SELECT id,status,request_expires_at,upload_expires_at FROM file_upload_approval_requests "
            "WHERE user_id=? AND group_id=? AND name=? AND size=? "
            "AND status IN ('pending','approved') ORDER BY created_at DESC LIMIT 1",
            (user["id"], body.group_id, name, body.size),
        ).fetchone()
        if existing:
            expires = existing["request_expires_at"] if existing["status"] == "pending" else existing["upload_expires_at"]
            return {
                "decision": "approval_required",
                "request_id": existing["id"],
                "status": existing["status"],
                "expires_at": int(expires or 0),
                "reason": policy["reason"],
            }
        pending_count = int(conn.execute(
            "SELECT COUNT(*) FROM file_upload_approval_requests WHERE user_id=? AND status='pending'",
            (user["id"],),
        ).fetchone()[0] or 0)
        if pending_count >= 5:
            raise core.HTTPException(429, "You already have five restricted-file requests awaiting review")
        request_id = core.uuid.uuid4().hex
        declared_mime = core.re.sub(r"[\x00-\x1f\x7f]", "", body.declared_mime)[:160]
        conn.execute(
            "INSERT INTO file_upload_approval_requests "
            "(id,user_id,group_id,name,size,extension,declared_mime,reason_code,reason,status,created_at,request_expires_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,'pending',?,?)",
            (request_id, user["id"], body.group_id, name, body.size,
             str(policy["extension"]), declared_mime, str(policy["reason_code"]),
             str(policy["reason"]), timestamp, timestamp + REQUEST_TTL_SECONDS),
        )
        core._audit_security_event(
            conn, request, event_type="file_upload_approval_requested", result="success",
            actor_user_id=int(user["id"]), action_scope="file.upload.approval.request",
            metadata={
                "request_id": request_id, "group_id": body.group_id, "filename": name,
                "extension": str(policy["extension"]), "declared_mime": declared_mime,
                "size": body.size, "reason_code": str(policy["reason_code"]),
            },
            severity="informational",
        )
    return {
        "decision": "approval_required",
        "request_id": request_id,
        "status": "pending",
        "expires_at": timestamp + REQUEST_TTL_SECONDS,
        "reason": policy["reason"],
    }


@router.get("/api/uploads/preflight/{request_id}")
def upload_preflight_status(request_id: str, response: core.Response,
                            user: dict = core.Depends(core.current_user)):
    with core.db() as conn:
        _expire_requests(conn, core.now())
        row = conn.execute(
            "SELECT id,status,request_expires_at,upload_expires_at,decision_note "
            "FROM file_upload_approval_requests WHERE id=? AND user_id=?",
            (request_id, user["id"]),
        ).fetchone()
    if not row:
        raise core.HTTPException(404, "File approval request not found")
    response.headers["Cache-Control"] = "no-store"
    return {
        "id": row["id"],
        "status": row["status"],
        "expires_at": int(row["upload_expires_at"] if row["status"] in {"approved", "consumed"} else row["request_expires_at"]),
        "note": row["decision_note"] or "",
    }


@router.get("/api/admin/file-approvals")
def list_file_approval_requests(response: core.Response,
                                admin: dict = core.Depends(core.admin_user)):
    with core.db() as conn:
        timestamp = core.now()
        _expire_requests(conn, timestamp)
        rows = conn.execute(
            "SELECT r.*,u.username,u.display_name,g.name AS group_name "
            "FROM file_upload_approval_requests r "
            "JOIN users u ON u.id=r.user_id JOIN groups g ON g.id=r.group_id "
            "WHERE r.status='pending' ORDER BY r.created_at ASC LIMIT 100"
        ).fetchall()
    response.headers["Cache-Control"] = "no-store"
    return [_request_dict(row) for row in rows]


@router.post("/api/admin/file-approvals/{request_id}/decision")
def decide_file_approval(request_id: str, body: ApprovalDecisionIn, request: core.Request,
                         admin: dict = core.Depends(core.admin_user)):
    if body.decision not in {"approve", "reject"}:
        raise core.HTTPException(422, "Choose approve or reject")
    core._require_step_up(request, admin, f"admin.file_upload_approval:{request_id}")
    timestamp = core.now()
    with core.db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _expire_requests(conn, timestamp)
        row = conn.execute(
            "SELECT * FROM file_upload_approval_requests WHERE id=? AND status='pending'",
            (request_id,),
        ).fetchone()
        if not row:
            raise core.HTTPException(404, "This file approval request is no longer pending")
        if body.decision == "approve":
            conn.execute(
                "UPDATE file_upload_approval_requests SET status='approved',decided_at=?,decided_by_user_id=?,"
                "decision_note=?,upload_expires_at=? WHERE id=? AND status='pending'",
                (timestamp, admin["id"], core.re.sub(r"[\x00-\x1f\x7f]", "", body.note)[:200].strip(), timestamp + APPROVED_UPLOAD_TTL_SECONDS, request_id),
            )
            event_type = "admin_file_upload_approved"
            severity = "medium"
        else:
            conn.execute(
                "UPDATE file_upload_approval_requests SET status='rejected',decided_at=?,decided_by_user_id=?,"
                "decision_note=? WHERE id=? AND status='pending'",
                (timestamp, admin["id"], core.re.sub(r"[\x00-\x1f\x7f]", "", body.note)[:200].strip(), request_id),
            )
            event_type = "admin_file_upload_rejected"
            severity = "medium"
        core._audit_security_event(
            conn, request, event_type=event_type, result="success", actor_user_id=int(admin["id"]),
            target_user_id=int(row["user_id"]), action_scope=f"admin.file_upload_approval:{request_id}",
            metadata={
                "request_id": request_id, "group_id": int(row["group_id"]),
                "filename": row["name"], "extension": row["extension"],
                "size": int(row["size"]), "decision": body.decision,
                "requester_is_approver": int(row["user_id"]) == int(admin["id"]),
            },
            severity=severity,
        )
    return {"ok": True, "decision": body.decision, "request_id": request_id}
