"""Regression tests for admin password resets, group profiles and account factors."""
from __future__ import annotations

from contextlib import contextmanager
import re
from app.db import db
from tests.helpers import TestClient, _FastAPITestClient, _test_totp_code, app, PW


@contextmanager
def _managed_client(client_type=TestClient):
    client = client_type(app)
    try:
        yield client
    finally:
        client.close()


def _create_member(admin, username: str) -> int:
    response = admin.post("/api/admin/users", json={"username": username, "password": PW})
    assert response.status_code == 200, response.text
    with db() as conn:
        return int(conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()[0])


def test_admin_can_reset_another_account_password_with_totp_only(admin):
    uid = _create_member(admin, "admin_reset_target")
    with _managed_client(TestClient) as target:
        logged_in = target.post("/api/login", json={"username": "admin_reset_target", "password": PW})
        assert logged_in.status_code == 200
        assert target.get("/api/me").status_code == 200
        admin_id = int(admin.get("/api/me").json()["id"])
        code = _test_totp_code(admin_id)
        reset = admin.post(f"/api/admin/accounts/{uid}/password", json={
            "new_password": "NewSecurePassphrase-2048", "code": code,
        })
        assert reset.status_code == 200, reset.text
        assert reset.json()["username"] == "admin_reset_target"
        assert reset.json()["sessions_revoked"] >= 1
        assert target.get("/api/me").status_code == 401

    with _managed_client(TestClient) as old_login:
        assert old_login.post("/api/login", json={
            "username": "admin_reset_target", "password": PW,
        }).status_code == 401
    with _managed_client(TestClient) as new_login:
        result = new_login.post("/api/login", json={
            "username": "admin_reset_target", "password": "NewSecurePassphrase-2048",
        })
        assert result.status_code == 200, result.text
        assert new_login.get("/api/me").status_code == 200


def test_admin_password_reset_requires_fresh_authenticator_code(admin):
    uid = _create_member(admin, "admin_reset_code_required")
    bad = admin.post(f"/api/admin/accounts/{uid}/password", json={
        "new_password": "AnotherSecurePassword-55", "code": "000000",
    })
    assert bad.status_code == 403
    with db() as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE id=?", (uid,)).fetchone()
        from app.security import verify_password
        assert verify_password(row["password_hash"], "AnotherSecurePassword-55") is False


def test_group_creation_accepts_image_and_bio_and_enforces_500_words(admin):
    username = "group_image_member"
    uid = _create_member(admin, username)
    image_data = (
        "data:image/png;base64,"
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/nXsAAAAASUVORK5CYII="
    )
    created = admin.post("/api/groups", json={
        "name": "Group profile media test", "kind": "chat", "members": [username],
        "bio": "A small group description for testing.", "avatar_data": image_data,
    })
    assert created.status_code == 200, created.text
    group = created.json()
    assert group["bio"] == "A small group description for testing."
    assert group["avatar_url"] == f"/api/groups/{group['id']}/avatar"
    image = admin.get(group["avatar_url"])
    assert image.status_code == 200
    assert image.headers["content-type"].startswith("image/png")

    overflow = admin.post("/api/groups", json={
        "name": "Group bio over limit", "kind": "chat", "members": [],
        "bio": " ".join(["word"] * 501),
    })
    assert overflow.status_code == 422

    with _managed_client(TestClient) as other:
        other_login = other.post("/api/login", json={"username": username, "password": PW})
        assert other_login.status_code == 200
        assert other.get(group["avatar_url"]).status_code == 200


def test_member_password_change_requires_enrolled_totp(admin):
    _create_member(admin, "password_totp_required")
    with _managed_client(_FastAPITestClient) as member:
        assert member.post("/api/login", json={
            "username": "password_totp_required", "password": PW,
        }).status_code == 200
        denied = member.post("/api/me/security/verify", json={
            "password": PW, "action_scope": "account.password.change.v2",
        })
        assert denied.status_code == 403
        assert "Enable authenticator" in denied.json()["detail"]


def test_account_delete_requires_both_current_totp_and_unused_recovery(admin):
    _create_member(admin, "delete_two_factor_check")
    with _managed_client(_FastAPITestClient) as member:
        assert member.post("/api/login", json={
            "username": "delete_two_factor_check", "password": PW,
        }).status_code == 200
        setup = member.post("/api/me/totp/setup", json={"password": PW})
        assert setup.status_code == 200
        from app.main import _totp_code, now
        enabled = member.post("/api/me/totp/enable", json={
            "code": _totp_code(setup.json()["secret"], now() // 30),
        })
        assert enabled.status_code == 200
        assert len(enabled.json()["recovery_codes"]) == 12
        recovery = enabled.json()["recovery_codes"][0]
        counter_code = _totp_code(setup.json()["secret"], now() // 30 + 1)

        missing_recovery = member.post("/api/me/security/verify", json={
            "password": PW, "code": counter_code, "action_scope": "account.delete.v2",
        })
        assert missing_recovery.status_code == 403
        assert "authenticator code and one unused recovery code" in missing_recovery.json()["detail"]

        issued = member.post("/api/me/security/verify", json={
            "password": PW, "code": counter_code, "recovery_code": recovery,
            "action_scope": "account.delete.v2",
        })
        assert issued.status_code == 200, issued.text
        replay = member.post("/api/me/security/verify", json={
            "password": PW, "code": _totp_code(setup.json()["secret"], now() // 30 + 2),
            "recovery_code": recovery, "action_scope": "account.delete.v2",
        })
        assert replay.status_code == 403
        with db() as conn:
            assert conn.execute(
                "SELECT COUNT(*) FROM totp_recovery_codes WHERE user_id=? AND used_at IS NULL",
                (int(member.get("/api/me").json()["id"]),),
            ).fetchone()[0] == 11


def test_admin_account_deletion_requires_totp_and_one_recovery_code(admin):
    username = "admin_delete_factor_target"
    uid = _create_member(admin, username)
    admin_id = int(admin.get("/api/me").json()["id"])
    from app.main import _generate_recovery_codes
    with db() as conn:
        recovery_codes = _generate_recovery_codes(conn, admin_id)
    code = _test_totp_code(admin_id)

    missing_recovery = admin.post("/api/me/security/verify", json={
        "password": PW,
        "code": code,
        "action_scope": f"admin.account.delete.v2:{uid}",
    })
    assert missing_recovery.status_code == 403
    assert "one unused recovery code" in missing_recovery.json()["detail"]

    verified = admin.post("/api/me/security/verify", json={
        "password": PW,
        "code": code,
        "recovery_code": recovery_codes[0],
        "action_scope": f"admin.account.delete.v2:{uid}",
    })
    assert verified.status_code == 200, verified.text
    deleted = admin.request(
        "DELETE", f"/api/admin/accounts/{uid}",
        json={"confirmation": f"DELETE @{username}"},
        headers={"X-Xaciona-Step-Up": verified.json()["grant"]},
    )
    assert deleted.status_code == 200, deleted.text
    with db() as conn:
        assert conn.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone() is None
        assert conn.execute(
            "SELECT COUNT(*) FROM totp_recovery_codes WHERE user_id=? AND used_at IS NULL",
            (admin_id,),
        ).fetchone()[0] == 11


def test_settings_footer_and_recovery_count_use_clean_accessible_controls():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    shell = (root / "app/static/app-shell.js").read_text(encoding="utf-8")
    foundation = (root / "app/static/app-foundation.js").read_text(encoding="utf-8")
    dialog_source = (root / "app/static/app-dialogs.js").read_text(encoding="utf-8")
    controls_css = (root / "app/static/style-account-controls.css").read_text(encoding="utf-8")
    assert 'disabled: settingsOpen' in shell
    assert 'start-chat-disabled' in shell
    assert 'kids.forEach(appendChild)' in foundation
    assert 'h("span", {}, "Unused recovery codes: "), remaining, h("span", {}, " codes.")' in dialog_source
    assert ':root[data-theme="dark"] .start-chat:disabled' in controls_css
    assert '.start-chat.start-chat-disabled' in controls_css


def test_step_up_accepts_displayed_eight_character_group_recovery_code_format():
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    source = (root / "app/static/app-foundation.js").read_text(encoding="utf-8")
    pattern_match = re.search(r"if \(!/(.*?)/\.test\(enteredRecovery\)\)", source)
    assert pattern_match, "The recovery-code format validator must remain explicit"
    validator = re.compile(pattern_match.group(1))
    displayed = "A1B2C3D4-E5F60718-192A3B4C-5D6E7F80"
    assert validator.fullmatch(displayed)
    assert validator.fullmatch(displayed.replace("-", ""))
    assert not validator.fullmatch("A1B2C3D4-E5F6-0718-192A-3B4C5D6E7F80")


def test_deactivation_picker_uses_custom_theme_aware_calendar():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    picker = (root / "app/static/app-deactivation-calendar.js").read_text(encoding="utf-8")
    css = (root / "app/static/style-account-controls.css").read_text(encoding="utf-8")
    assert "type: \"date\"" not in picker
    assert "deactivate-period-drawer" in picker
    assert "deactivate-calendar" in picker
    assert "background: #fff" in css
    assert re.search(r"\.deactivate-calendar-header\s*\{[^}]*background:\s*#000", css)
    assert ':root[data-theme="dark"] .deactivate-calendar-header' not in css
    assert ':root[data-theme="system"] .deactivate-calendar-header' not in css


def test_personal_password_change_requires_fresh_totp_not_recovery_code(admin):
    username = "password_change_totp_factor"
    _create_member(admin, username)
    with _managed_client(_FastAPITestClient) as member:
        assert member.post("/api/login", json={"username": username, "password": PW}).status_code == 200
        setup = member.post("/api/me/totp/setup", json={"password": PW})
        assert setup.status_code == 200, setup.text
        from app.main import _totp_code, now
        enabled = member.post("/api/me/totp/enable", json={
            "code": _totp_code(setup.json()["secret"], now() // 30),
        })
        assert enabled.status_code == 200, enabled.text
        recovery = enabled.json()["recovery_codes"][0]

        recovery_only = member.post("/api/me/security/verify", json={
            "password": PW,
            "recovery_code": recovery,
            "action_scope": "account.password.change.v2",
        })
        assert recovery_only.status_code == 403
        assert "authenticator code" in recovery_only.json()["detail"].lower()

        grant = member.post("/api/me/security/verify", json={
            "password": PW,
            "code": _totp_code(setup.json()["secret"], now() // 30 + 1),
            "action_scope": "account.password.change.v2",
        })
        assert grant.status_code == 200, grant.text
        changed = member.post("/api/me/password", json={
            "new_password": "PasswordChanged-With-2FA-2026",
        }, headers={"X-Xaciona-Step-Up": grant.json()["grant"]})
        assert changed.status_code == 200, changed.text
        assert member.get("/api/me").status_code == 200
        with db() as conn:
            row = conn.execute("SELECT password_hash FROM users WHERE username=?", (username,)).fetchone()
            from app.security import verify_password
            assert verify_password(row["password_hash"], "PasswordChanged-With-2FA-2026")
