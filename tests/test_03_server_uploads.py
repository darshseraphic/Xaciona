"""Integration tests for this XACIONA subsystem."""
from __future__ import annotations

import pytest
from tests.helpers import TestClient, _FastAPITestClient, app, PW, login, _next, _test_totp_code

def test_admin_server_dashboard_and_storage_quota(admin):
    from app.db import db

    # The Server dashboard is restricted to global administrators.
    created = admin.post("/api/admin/users", json={"username": "server_reader", "password": PW})
    assert created.status_code == 200
    reader, login_response = login("server_reader")
    assert login_response.status_code == 200
    assert reader.get("/api/admin/server/dashboard").status_code == 403
    assert reader.patch("/api/admin/server/settings", json={"max_storage_gb": 2}).status_code == 403

    dashboard = admin.get("/api/admin/server/dashboard")
    assert dashboard.status_code == 200
    data = dashboard.json()
    assert data["max_storage_gb"] == 1
    assert data["reserve_gb"] == 1
    assert data["storage"]["hard_limit_bytes"] == 2 * 1024**3
    assert any(u["username"] == "server_reader" for u in data["users"])
    reader_user = next(u for u in data["users"] if u["username"] == "server_reader")
    assert "General" in reader_user["groups"]
    assert reader_user["files_uploaded"] == 0
    assert reader_user["activity"] in {"online", "offline"}
    assert data["monitor"]["available"] is True
    assert {"cpu_percent", "ram_percent", "process_memory_bytes", "network_rx_bytes_per_sec", "network_tx_bytes_per_sec", "gpu"}.issubset(data["monitor"])

    # User rows count currently stored uploads and avoid duplicate group labels
    # when a chat group has several members.
    second = admin.post("/api/admin/users", json={"username": "server_reader_two", "password": PW})
    assert second.status_code == 200
    general_id = next(g["id"] for g in admin.get("/api/groups").json() if g["name"] == "General")
    with db() as conn:
        conn.execute(
            "INSERT INTO files (id,group_id,uploader_id,name,size,mime,created_at) VALUES (?,?,?,?,?,?,?)",
            ("server-user-file", general_id, reader_user["id"], "small.bin", 12345, "application/octet-stream", 1),
        )
    try:
        refreshed = admin.get("/api/admin/server/dashboard").json()
        refreshed_reader = next(u for u in refreshed["users"] if u["username"] == "server_reader")
        assert refreshed_reader["files_uploaded"] == 1
        assert refreshed_reader["file_bytes"] == 12345
        assert refreshed_reader["groups"].count("General") == 1
    finally:
        with db() as conn:
            conn.execute("DELETE FROM files WHERE id=?", ("server-user-file",))

    # Administrators can enter large whole-GB quotas, including enterprise-scale values.
    configured = admin.patch("/api/admin/server/settings", json={"max_storage_gb": 2048})
    assert configured.status_code == 200
    assert configured.json()["max_storage_gb"] == 2048
    assert admin.get("/api/admin/server/dashboard").json()["max_storage_gb"] == 2048
    assert configured.json()["storage"]["limit_bytes"] == 2048 * 1024**3
    assert admin.patch("/api/admin/server/settings", json={"max_storage_gb": 0}).status_code == 422
    assert admin.patch("/api/admin/server/settings", json={"max_storage_gb": 1_048_577}).status_code == 422
    assert admin.patch("/api/admin/server/settings", json={"max_storage_gb": 1}).status_code == 200

    # Simulate stored data in the emergency reserve and ensure the dashboard
    # warns the administrator and rejects an upload that would exceed 1+1 GB.
    admin_user = admin.get("/api/me").json()
    general_id = next(g["id"] for g in admin.get("/api/groups").json() if g["name"] == "General")
    fake_file_id = "server-quota-reserve-test"
    with db() as conn:
        conn.execute(
            "INSERT INTO files (id,group_id,uploader_id,name,size,mime,created_at) VALUES (?,?,?,?,?,?,?)",
            (fake_file_id, general_id, admin_user["id"], "quota-test.bin", 1024**3 + 10 * 1024**2,
             "application/octet-stream", 1),
        )
    try:
        snapshot = admin.get("/api/admin/server/dashboard").json()["storage"]
        assert snapshot["warning_active"] is True
        assert snapshot["reserve_used_bytes"] >= 10 * 1024**2
        rejected = admin.post("/api/uploads", json={"group_id": general_id, "name": "too-large.bin", "size": 1024**3})
        assert rejected.status_code == 507
    finally:
        with db() as conn:
            conn.execute("DELETE FROM files WHERE id=?", (fake_file_id,))


def test_upload_chunk_has_hard_actual_size_limit(admin):
    from app.config import UPLOAD_CHUNK_BYTES

    general_id = next(g["id"] for g in admin.get("/api/groups").json() if g["name"] == "General")
    started = admin.post("/api/uploads", json={
        "group_id": general_id, "name": "chunk-limit.bin", "size": UPLOAD_CHUNK_BYTES + 1,
    })
    assert started.status_code == 200
    upload_id = started.json()["id"]
    try:
        response = admin.put(f"/api/uploads/{upload_id}?offset=0", content=b"x" * (UPLOAD_CHUNK_BYTES + 1))
        assert response.status_code == 413
        assert admin.get(f"/api/uploads/{upload_id}").json()["received"] == 0
    finally:
        admin.delete(f"/api/uploads/{upload_id}")


