"""Security Layer 7.2 metadata-only file-type approval workflow tests."""
from __future__ import annotations

import uuid

from app.db import db
from tests.helpers import PW, login, _test_totp_code


def _grant_admin_scope(admin, scope: str) -> dict[str, str]:
    admin_id = int(admin.get("/api/me").json()["id"])
    verification = admin.post("/api/me/security/verify", json={
        "password": PW,
        "code": _test_totp_code(admin_id),
        "action_scope": scope,
    })
    assert verification.status_code == 200, verification.text
    return {"X-Xaciona-Step-Up": verification.json()["grant"]}


def test_file_policy_routes_safe_files_and_requires_review_for_restricted_types(admin):
    from app.file_policy import evaluate_upload_policy

    assert evaluate_upload_policy("portrait.jpg")["requires_approval"] is False
    assert evaluate_upload_policy("document.pdf")["requires_approval"] is False
    assert evaluate_upload_policy("archive.zip")["requires_approval"] is True
    assert evaluate_upload_policy("setup.exe")["requires_approval"] is True
    assert evaluate_upload_policy("photo.exe.jpg")["reason_code"] == "suspicious_double_extension"
    assert evaluate_upload_policy("unknown.customtype")["requires_approval"] is True

    general_id = next(g["id"] for g in admin.get("/api/groups").json() if g["name"] == "General")
    safe = admin.post("/api/uploads/preflight", json={
        "group_id": general_id, "name": "portrait.jpg", "size": 128, "declared_mime": "image/jpeg",
    })
    assert safe.status_code == 200, safe.text
    assert safe.json()["decision"] == "allowed"


def test_restricted_file_requires_metadata_approval_before_upload(admin):
    username = "fileapproval_" + uuid.uuid4().hex[:10]
    created = admin.post("/api/admin/users", json={"username": username, "password": PW})
    assert created.status_code == 200, created.text
    uploader, login_response = login(username)
    assert login_response.status_code == 200, login_response.text
    general_id = next(g["id"] for g in uploader.get("/api/groups").json() if g["name"] == "General")
    request_id = None
    upload_id = None
    try:
        preflight = uploader.post("/api/uploads/preflight", json={
            "group_id": general_id,
            "name": "installer.exe",
            "size": 4096,
            "declared_mime": "application/x-msdownload",
        })
        assert preflight.status_code == 200, preflight.text
        body = preflight.json()
        assert body["decision"] == "approval_required"
        assert body["status"] == "pending"
        request_id = body["request_id"]

        # Approval stores metadata only; no upload reservation or file bytes exist.
        with db() as conn:
            request_row = conn.execute(
                "SELECT * FROM file_upload_approval_requests WHERE id=?", (request_id,)
            ).fetchone()
            assert request_row is not None
            assert request_row["name"] == "installer.exe"
            assert int(request_row["size"]) == 4096
            assert request_row["status"] == "pending"
            assert conn.execute("SELECT COUNT(*) FROM uploads WHERE user_id=?", (created.json()["id"],)).fetchone()[0] == 0

        # Attempts to bypass preflight do not create upload reservations.
        bypass = uploader.post("/api/uploads", json={
            "group_id": general_id, "name": "installer.exe", "size": 4096,
        })
        assert bypass.status_code == 428, bypass.text
        pending_use = uploader.post("/api/uploads", json={
            "group_id": general_id, "name": "installer.exe", "size": 4096,
            "approval_request_id": request_id,
        })
        assert pending_use.status_code == 403, pending_use.text
        with db() as conn:
            assert conn.execute("SELECT COUNT(*) FROM uploads WHERE user_id=?", (created.json()["id"],)).fetchone()[0] == 0

        # Non-administrators cannot inspect the approval queue.
        assert uploader.get("/api/admin/file-approvals").status_code == 403
        queue = admin.get("/api/admin/file-approvals")
        assert queue.status_code == 200, queue.text
        queued = next(item for item in queue.json() if item["id"] == request_id)
        assert queued["username"] == username
        assert queued["name"] == "installer.exe"
        assert queued["size"] == 4096

        scope = f"admin.file_upload_approval:{request_id}"
        headers = _grant_admin_scope(admin, scope)
        decision = admin.post(
            f"/api/admin/file-approvals/{request_id}/decision",
            json={"decision": "approve"}, headers=headers,
        )
        assert decision.status_code == 200, decision.text
        assert uploader.get(f"/api/uploads/preflight/{request_id}").json()["status"] == "approved"

        # Exact filename, size and destination must match the approval.
        mismatch = uploader.post("/api/uploads", json={
            "group_id": general_id, "name": "other.exe", "size": 4096,
            "approval_request_id": request_id,
        })
        assert mismatch.status_code == 403
        valid = uploader.post("/api/uploads", json={
            "group_id": general_id, "name": "installer.exe", "size": 4096,
            "approval_request_id": request_id,
        })
        assert valid.status_code == 200, valid.text
        upload_id = valid.json()["id"]
        with db() as conn:
            consumed = conn.execute(
                "SELECT status,consumed_at,upload_id FROM file_upload_approval_requests WHERE id=?",
                (request_id,),
            ).fetchone()
            assert consumed["status"] == "consumed"
            assert consumed["consumed_at"] is not None
            assert consumed["upload_id"] == upload_id

        replay = uploader.post("/api/uploads", json={
            "group_id": general_id, "name": "installer.exe", "size": 4096,
            "approval_request_id": request_id,
        })
        assert replay.status_code == 403
        assert uploader.delete(f"/api/uploads/{upload_id}").status_code == 200
        upload_id = None
    finally:
        if upload_id:
            uploader.delete(f"/api/uploads/{upload_id}")
        if request_id:
            with db() as conn:
                conn.execute("DELETE FROM file_upload_approval_requests WHERE id=?", (request_id,))
        uploader.close()


def test_rejected_file_approval_never_creates_upload_reservation(admin):
    username = "filereject_" + uuid.uuid4().hex[:10]
    created = admin.post("/api/admin/users", json={"username": username, "password": PW})
    assert created.status_code == 200, created.text
    uploader, login_response = login(username)
    assert login_response.status_code == 200, login_response.text
    general_id = next(g["id"] for g in uploader.get("/api/groups").json() if g["name"] == "General")
    request_id = None
    try:
        preflight = uploader.post("/api/uploads/preflight", json={
            "group_id": general_id, "name": "script.ps1", "size": 64,
            "declared_mime": "text/plain",
        })
        assert preflight.status_code == 200, preflight.text
        request_id = preflight.json()["request_id"]
        scope = f"admin.file_upload_approval:{request_id}"
        headers = _grant_admin_scope(admin, scope)
        rejected = admin.post(
            f"/api/admin/file-approvals/{request_id}/decision",
            json={"decision": "reject", "note": "Not permitted for this workspace."},
            headers=headers,
        )
        assert rejected.status_code == 200, rejected.text
        status = uploader.get(f"/api/uploads/preflight/{request_id}")
        assert status.status_code == 200
        assert status.json()["status"] == "rejected"
        denied = uploader.post("/api/uploads", json={
            "group_id": general_id, "name": "script.ps1", "size": 64,
            "approval_request_id": request_id,
        })
        assert denied.status_code == 403
        with db() as conn:
            assert conn.execute("SELECT COUNT(*) FROM uploads WHERE user_id=?", (created.json()["id"],)).fetchone()[0] == 0
    finally:
        if request_id:
            with db() as conn:
                conn.execute("DELETE FROM file_upload_approval_requests WHERE id=?", (request_id,))
        uploader.close()


def test_preflight_rejects_file_content_fields_and_oversize_without_storing_metadata(admin):
    general_id = next(g["id"] for g in admin.get("/api/groups").json() if g["name"] == "General")
    with_content = admin.post("/api/uploads/preflight", json={
        "group_id": general_id, "name": "payload.exe", "size": 12,
        "file_content": "must-not-be-accepted",
    })
    assert with_content.status_code == 422
    too_large = admin.post("/api/uploads/preflight", json={
        "group_id": general_id, "name": "payload.exe", "size": 16 * 1024**3 + 1,
    })
    assert too_large.status_code == 413


def test_global_admin_can_approve_own_restricted_upload_with_fresh_step_up(admin):
    """The sole global admin can authorize a restricted type after re-verifying."""
    general_id = next(g["id"] for g in admin.get("/api/groups").json() if g["name"] == "General")
    request_id = None
    upload_id = None
    try:
        preflight = admin.post("/api/uploads/preflight", json={
            "group_id": general_id,
            "name": "admin-tool.exe",
            "size": 32,
            "declared_mime": "application/x-msdownload",
        })
        assert preflight.status_code == 200, preflight.text
        request_id = preflight.json()["request_id"]

        scope = f"admin.file_upload_approval:{request_id}"
        headers = _grant_admin_scope(admin, scope)
        approved = admin.post(
            f"/api/admin/file-approvals/{request_id}/decision",
            json={"decision": "approve"}, headers=headers,
        )
        assert approved.status_code == 200, approved.text

        # The permission is usable once, only for the approved name, size and group.
        upload = admin.post("/api/uploads", json={
            "group_id": general_id,
            "name": "admin-tool.exe",
            "size": 32,
            "approval_request_id": request_id,
        })
        assert upload.status_code == 200, upload.text
        upload_id = upload.json()["id"]
        replay = admin.post("/api/uploads", json={
            "group_id": general_id,
            "name": "admin-tool.exe",
            "size": 32,
            "approval_request_id": request_id,
        })
        assert replay.status_code == 403
    finally:
        if upload_id:
            admin.delete(f"/api/uploads/{upload_id}")
        if request_id:
            with db() as conn:
                conn.execute("DELETE FROM file_upload_approval_requests WHERE id=?", (request_id,))
