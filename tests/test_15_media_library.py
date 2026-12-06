"""Regression tests for cross-conversation shared media browsing."""
from __future__ import annotations

import uuid

from app.config import FILES_DIR
from app.db import db
from tests.helpers import TestClient, app, login, PW


def _insert_shared_item(group_id: int, user_id: int, name: str, mime: str, body: str = "") -> str:
    file_id = "media-library-" + uuid.uuid4().hex
    FILES_DIR.mkdir(parents=True, exist_ok=True)
    (FILES_DIR / file_id).write_bytes(b"test-media-content")
    with db() as conn:
        conn.execute(
            "INSERT INTO files (id,group_id,uploader_id,name,size,mime,created_at) VALUES (?,?,?,?,?,?,?)",
            (file_id, group_id, user_id, name, 19, mime, 1_800_000_000),
        )
        conn.execute(
            "INSERT INTO messages (group_id,user_id,body,file_id,created_at) VALUES (?,?,?,?,?)",
            (group_id, user_id, body, file_id, 1_800_000_000),
        )
    return file_id


def test_media_library_returns_media_and_other_files_from_member_groups(admin):
    user = admin.get("/api/me").json()
    groups = admin.get("/api/groups").json()
    general_id = next(group["id"] for group in groups if group["name"] == "General")
    image_id = _insert_shared_item(general_id, user["id"], "holiday.jpg", "image/jpeg")
    archive_id = _insert_shared_item(general_id, user["id"], "photos.zip", "application/zip")
    try:
        media = admin.get("/api/media?kind=media").json()["items"]
        docs = admin.get("/api/media?kind=docs").json()["items"]
        assert any(item["file"]["id"] == image_id and item["file"]["image"] for item in media)
        assert not any(item["file"]["id"] == archive_id for item in media)
        assert any(item["file"]["id"] == archive_id and item["file"]["mime"] == "application/zip" for item in docs)
    finally:
        with db() as conn:
            conn.execute("DELETE FROM messages WHERE file_id IN (?,?)", (image_id, archive_id))
            conn.execute("DELETE FROM files WHERE id IN (?,?)", (image_id, archive_id))
        (FILES_DIR / image_id).unlink(missing_ok=True)
        (FILES_DIR / archive_id).unlink(missing_ok=True)


def test_media_library_links_and_membership_scoping(admin):
    user = admin.get("/api/me").json()
    general_id = next(group["id"] for group in admin.get("/api/groups").json() if group["name"] == "General")
    with db() as conn:
        conn.execute(
            "INSERT INTO messages (group_id,user_id,body,created_at) VALUES (?,?,?,?)",
            (general_id, user["id"], "Read https://example.com/docs and https://example.org/help.", 1_800_000_001),
        )
    links = admin.get("/api/media?kind=links").json()["items"]
    assert {item["url"] for item in links} >= {"https://example.com/docs", "https://example.org/help"}

    username = "media_guest_" + uuid.uuid4().hex[:8]
    created = admin.post("/api/admin/users", json={"username": username, "password": PW})
    assert created.status_code == 200
    guest, login_response = login(username)
    assert login_response.status_code == 200
    # The new user is a General member, but cannot see content in an unrelated private group.
    private_name = "Media private " + uuid.uuid4().hex[:8]
    private_group = admin.post("/api/groups", json={"name": private_name, "kind": "chat", "members": []}).json()
    private_file_id = _insert_shared_item(private_group["id"], user["id"], "secret.png", "image/png")
    try:
        guest_items = guest.get("/api/media?kind=media").json()["items"]
        assert not any(item["file"]["id"] == private_file_id for item in guest_items)
        assert guest.get("/api/media?kind=invalid").status_code == 422
    finally:
        with db() as conn:
            conn.execute("DELETE FROM groups WHERE id=?", (private_group["id"],))
        (FILES_DIR / private_file_id).unlink(missing_ok=True)


def test_media_library_requires_authentication():
    with TestClient(app) as client:
        assert client.get("/api/media?kind=media").status_code == 401


def test_media_workspace_navigation_assets_are_present():
    with TestClient(app) as client:
        page = client.get("/").text
        nav_js = client.get("/static/app-shell.js?v=chat-actions-2026-12-06-r6").text
        media_js = client.get("/static/app-media-library.js?v=media-capsule-filters-2026-12-06-r1").text
        styles = client.get("/static/style-workspace-nav.css?v=media-capsule-filters-2026-12-06-r1").text
        responsive_styles = client.get("/static/style-workspace-responsive.css?v=chat-actions-regression-fix-2026-12-06-r1").text
    assert 'class: "app-nav"' in nav_js
    assert "openMediaWorkspace" in nav_js
    assert "Media" in media_js and "Docs" in media_js and "Links" in media_js
    assert "grid-template-columns: 80px 304px minmax(0, 1fr)" in styles
    assert "grid-template-columns: minmax(0, 1fr) !important" in responsive_styles
    assert "#nav-archive { display: none !important; }" in responsive_styles
    assert "media-library-enter-from-right" in responsive_styles and "media-library-enter-from-left" in responsive_styles
    assert 'class: "filter-tab media-library-tab"' in media_js
    assert 'class: "filter-tabs media-library-tabs"' in media_js
    assert 'data-active-index' in media_js
    assert "app-media-library.js?v=media-capsule-filters-2026-12-06-r1" in page
    assert "style-workspace-nav.css?v=media-capsule-filters-2026-12-06-r1" in page
    assert "style-workspace-responsive.css?v=media-capsule-filters-2026-12-06-r1" in page


def test_media_library_cursor_pagination_returns_distinct_pages(admin):
    user = admin.get("/api/me").json()
    general_id = next(group["id"] for group in admin.get("/api/groups").json() if group["name"] == "General")
    file_ids = [
        _insert_shared_item(general_id, user["id"], f"page-{index}.jpg", "image/jpeg")
        for index in range(6)
    ]
    try:
        first = admin.get("/api/media?kind=media&limit=1").json()
        assert len(first["items"]) == 1
        assert first["has_more"] is True
        assert first["next_before"] is not None

        second = admin.get(
            f"/api/media?kind=media&limit=1&before_id={first['next_before']}"
        ).json()
        assert len(second["items"]) == 1
        assert second["items"][0]["id"] != first["items"][0]["id"]
    finally:
        with db() as conn:
            conn.execute("DELETE FROM messages WHERE file_id IN ({})".format(",".join("?" for _ in file_ids)), file_ids)
            conn.execute("DELETE FROM files WHERE id IN ({})".format(",".join("?" for _ in file_ids)), file_ids)
        for file_id in file_ids:
            (FILES_DIR / file_id).unlink(missing_ok=True)
