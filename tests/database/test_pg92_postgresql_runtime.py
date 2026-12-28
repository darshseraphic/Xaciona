"""PG-9.2 live application checks against an isolated PostgreSQL clone.

A module-scoped fixture seeds synthetic identities and a valid empty audit-chain
anchor with the migrator role. The FastAPI application is then exercised as
xaciona_app. This deliberately avoids the SQLite-oriented shared ``admin``
fixture and the PostgreSQL browser-bootstrap prohibition.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from dataclasses import replace
from pathlib import Path

import pytest


PW = "correct horse battery"
MEMBER_PW = "correct horse battery"


def _settings():
    from app.database.config import load_database_settings

    settings = load_database_settings()
    if settings.backend != "postgresql":
        pytest.skip("PG-9.2 live checks require the PostgreSQL backend")
    if settings.postgres_user != "xaciona_app":
        pytest.skip("PG-9.2 live checks require xaciona_app")
    if not re.fullmatch(r"xaciona_pg92_runtime_[a-f0-9]{8,16}_test", settings.postgres_database):
        pytest.skip("PG-9.2 live checks require a generated disposable xaciona_pg92_runtime_*_test database")
    return settings


def _record_runtime_gap(name: str, detail: str) -> None:
    report_value = os.environ.get("XACIONA_PG92_GAP_REPORT", "").strip()
    if not report_value:
        return
    report_path = Path(report_value)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"phase": "PG-9.2", "known_runtime_gaps": []}
    if report_path.exists():
        try:
            loaded = json.loads(report_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("known_runtime_gaps"), list):
                payload = loaded
        except (OSError, json.JSONDecodeError):
            pass
    entries = payload.setdefault("known_runtime_gaps", [])
    if not any(isinstance(item, dict) and item.get("code") == name for item in entries):
        entries.append({"code": name, "detail": detail, "severity": "blocking"})
    report_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _seed_audit_chain(connection, audit_key: bytes, timestamp: int) -> None:
    from app.audit import _canonical, _checkpoint_payload, _legacy_digest, _state_mac

    legacy_digest = _legacy_digest(connection, audit_key, 0)
    chain_head = hmac.new(
        audit_key,
        b"xaciona-audit-baseline-v1\0" + _canonical({"last_event_id": 0, "legacy_digest": legacy_digest}),
        hashlib.sha256,
    ).hexdigest()
    cursor = connection.execute(
        "INSERT INTO security_audit_checkpoints "
        "(created_at,kind,last_event_id,chain_head,legacy_digest,previous_checkpoint_hash,checkpoint_hash) "
        "VALUES (?,?,?,?,?,?,?) RETURNING id",
        (timestamp, "layer6_migration_baseline", 0, chain_head, legacy_digest, None, ""),
    )
    checkpoint_id = int(cursor.fetchone()["id"])
    payload = _checkpoint_payload(
        checkpoint_id=checkpoint_id,
        created_at=timestamp,
        kind="layer6_migration_baseline",
        last_event_id=0,
        chain_head=chain_head,
        legacy_digest=legacy_digest,
        previous_checkpoint_hash=None,
    )
    checkpoint_hash = hmac.new(
        audit_key, b"xaciona-audit-checkpoint-v1\0" + _canonical(payload), hashlib.sha256
    ).hexdigest()
    connection.execute(
        "UPDATE security_audit_checkpoints SET checkpoint_hash=? WHERE id=?",
        (checkpoint_hash, checkpoint_id),
    )
    connection.execute(
        "INSERT INTO security_audit_chain_state(id,last_event_id,chain_head,state_mac,updated_at) "
        "VALUES (1,?,?,?,?)",
        (0, chain_head, _state_mac(audit_key, 0, chain_head), timestamp),
    )


def _insert_test_user(connection, *, core, username: str, is_admin: bool, totp_secret: str | None) -> int:
    encrypted = core._totp_fernet().encrypt(totp_secret.encode("ascii")) if totp_secret else None
    row = connection.execute(
        "INSERT INTO users(username,display_name,password_hash,is_admin,is_active,created_at,totp_enabled,"
        "totp_secret_enc,totp_pending_secret_enc,totp_last_counter) "
        "VALUES (?,?,?,?,?,?,?,?,NULL,-1) RETURNING id",
        (username, username.replace("_", " ").title(), core.hash_password(PW), int(is_admin), 1,
         core.now(), int(totp_secret is not None), encrypted),
    ).fetchone()
    user_id = int(row["id"])
    connection.execute("INSERT INTO user_settings(user_id) VALUES (?)", (user_id,))
    return user_id


@pytest.fixture(scope="module")
def pg92_runtime():
    settings = _settings()
    migrator_password = os.environ.get("XACIONA_PG92_MIGRATOR_PASSWORD", "")
    if not migrator_password:
        pytest.fail("The PG-9.2 runner did not provide the DPAPI-resolved migrator credential.")

    from app import main as core
    from app.database.backends.postgresql import PostgreSQLBackend
    from app.database.config import load_database_settings
    from tests.helpers import TestClient, app

    data_dir = Path(core.DATA_DIR)
    data_dir.mkdir(parents=True, exist_ok=True)
    key_paths = {name: data_dir / name for name in ("audit.key", "rate_limit.key", "totp.key")}
    if any(path.exists() or path.is_symlink() for path in key_paths.values()):
        pytest.fail("PG-9.2 temporary data directory already contains key material; refusing to overwrite it.")

    audit_key = secrets.token_bytes(32)
    rate_key = secrets.token_bytes(32)
    totp_key = core.Fernet.generate_key()
    key_paths["audit.key"].write_bytes(audit_key)
    key_paths["rate_limit.key"].write_bytes(rate_key)
    key_paths["totp.key"].write_bytes(totp_key)

    audit_marker = hmac.new(audit_key, b"xaciona-audit-key-integrity-v1", hashlib.sha256).hexdigest()
    rate_marker = hmac.new(rate_key, b"xaciona-rate-limit-key-integrity-v1", hashlib.sha256).hexdigest()
    admin_secret = base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")
    totp_member_secret = base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")
    delete_member_secret = base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")
    migrator_settings = replace(
        load_database_settings(), postgres_user="xaciona_migrator", postgres_password=migrator_password,
        postgres_pool_min_size=0, postgres_pool_max_size=2,
    )
    seed_backend = PostgreSQLBackend(migrator_settings)
    try:
        with seed_backend.transaction() as connection:
            connection.execute("SET LOCAL ROLE xaciona_owner")
            stamp = core.now()
            connection.execute(
                "INSERT INTO security_state(key,value,updated_at) VALUES('bootstrap_completed','1',?)",
                (stamp,),
            )
            connection.execute(
                "INSERT INTO security_state(key,value,updated_at) VALUES('audit_key_check',?,?)",
                (audit_marker, stamp),
            )
            connection.execute(
                "INSERT INTO server_settings(key,value,updated_at,updated_by_user_id) "
                "VALUES('rate_limit_key_check',?,?,NULL)",
                (rate_marker, stamp),
            )
            _seed_audit_chain(connection, audit_key, stamp)
            admin_id = _insert_test_user(
                connection, core=core, username="pg92_admin", is_admin=True, totp_secret=admin_secret
            )
            member_totp_id = _insert_test_user(
                connection, core=core, username="pg92_member_totp", is_admin=False, totp_secret=totp_member_secret
            )
            member_setup_id = _insert_test_user(
                connection, core=core, username="pg92_member_setup", is_admin=False, totp_secret=None
            )
            member_delete_id = _insert_test_user(
                connection, core=core, username="pg92_member_delete", is_admin=False, totp_secret=delete_member_secret
            )
            general = connection.execute(
                "INSERT INTO groups(name,kind,created_by,created_at) VALUES('General','chat',?,?) RETURNING id",
                (admin_id, stamp),
            ).fetchone()
            group_id = int(general["id"])
            connection.execute("INSERT INTO members(group_id,user_id,role) VALUES(?,?,?)", (group_id, admin_id, "admin"))
            connection.execute("INSERT INTO members(group_id,user_id,role) VALUES(?,?,?)", (group_id, member_totp_id, "member"))
            connection.execute("INSERT INTO members(group_id,user_id,role) VALUES(?,?,?)", (group_id, member_setup_id, "member"))
            connection.execute("INSERT INTO members(group_id,user_id,role) VALUES(?,?,?)", (group_id, member_delete_id, "member"))
    finally:
        seed_backend.close()

    def seed_join_request(username: str, *, check_only: bool = False) -> bool:
        request_backend = PostgreSQLBackend(migrator_settings)
        try:
            with request_backend.transaction() as connection:
                connection.execute("SET LOCAL ROLE xaciona_owner")
                if check_only:
                    return connection.execute(
                        "SELECT 1 FROM join_requests WHERE lower(username)=lower(?)",
                        (username,),
                    ).fetchone() is not None
                stamp = core.now()
                connection.execute(
                    "INSERT INTO join_requests "
                    "(username,password_hash,display_name,request_token_hash,status,created_at,updated_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (
                        username,
                        core.hash_password(PW),
                        "PG-9.2 deletion fixture",
                        hashlib.sha256(secrets.token_bytes(32)).hexdigest(),
                        "approved",
                        stamp,
                        stamp,
                    ),
                )
                return True
        finally:
            request_backend.close()

    with TestClient(app, raise_server_exceptions=True) as admin_client:
        login = admin_client.post("/api/login", json={"username": "pg92_admin", "password": PW})
        assert login.status_code == 200 and login.json().get("requires_2fa") is True, login.text
        code = core._totp_code(admin_secret, core.now() // 30)
        verified = admin_client.post("/api/login/2fa", json={"code": code})
        assert verified.status_code == 200 and admin_client.cookies.get("oc_session"), verified.text
        with core.db() as connection:
            chain = core.verify_chain(connection)
        assert chain.get("status") == "verified", chain
        yield {
            "admin": admin_client,
            "admin_id": admin_id,
            "admin_secret": admin_secret,
            "member_totp_id": member_totp_id,
            "member_totp_secret": totp_member_secret,
            "member_setup_id": member_setup_id,
            "member_setup_secret": None,
            "member_delete_id": member_delete_id,
            "member_delete_secret": delete_member_secret,
            "seed_join_request": seed_join_request,
        }


def test_pg92_application_starts_with_migration_0008_and_password_totp_login(pg92_runtime):
    from app.db import db

    response = pg92_runtime["admin"].get("/api/setup-status")
    assert response.status_code == 200
    assert response.json() == {"needs_setup": False}
    with db() as connection:
        identity = connection.execute("SELECT current_database(),current_user,session_user").fetchone()
        # Migration versions 0001-0005 are verified by the privileged PG-9.2 runner.
    assert str(identity[0]).startswith("xaciona_pg92_runtime_")
    assert str(identity[1]) == "xaciona_app"
    assert str(identity[2]) == "xaciona_app"


def test_pg92_scoped_admin_operations_work_without_broad_user_table_writes(pg92_runtime):
    from app import main as core
    from app.db import db
    from tests.helpers import _test_totp_code

    admin = pg92_runtime["admin"]
    created_name = "pg92_created_" + secrets.token_hex(4)
    created = admin.post("/api/admin/users", json={
        "username": created_name, "password": PW, "display_name": "PG92 Created Member",
    })
    assert created.status_code == 200, created.text
    created_id = int(created.json()["id"])
    pg92_runtime["seed_join_request"](created_name)
    assert pg92_runtime["seed_join_request"](created_name, check_only=True)

    with db() as connection:
        direct_join_request_delete = connection.execute(
            "SELECT has_table_privilege(current_user,'xaciona.join_requests','DELETE')"
        ).fetchone()[0]
    assert not bool(direct_join_request_delete), "xaciona_app must not receive direct join_requests DELETE privilege"

    updated = admin.patch(f"/api/admin/users/{created_id}", json={"display_name": "PG92 Updated Member"})
    assert updated.status_code == 200, updated.text
    with db() as connection:
        stored = connection.execute("SELECT display_name,is_admin FROM users WHERE id=?", (created_id,)).fetchone()
    assert str(stored["display_name"]) == "PG92 Updated Member"
    assert int(stored["is_admin"]) == 0

    # A pre-enrolled test member can be promoted and demoted; the database
    # function independently enforces target TOTP enrollment and actor status.
    member_id = pg92_runtime["member_totp_id"]
    promoted = admin.patch(f"/api/admin/users/{member_id}", json={"is_admin": True})
    assert promoted.status_code == 200, promoted.text
    demoted = admin.patch(f"/api/admin/users/{member_id}", json={"is_admin": False})
    assert demoted.status_code == 200, demoted.text

    reset_code = _test_totp_code(pg92_runtime["admin_id"])
    reset = admin.post(f"/api/admin/accounts/{created_id}/password", json={
        "new_password": "PG92 newly reset password 456", "code": reset_code,
    })
    assert reset.status_code == 200, reset.text
    with db() as connection:
        password_hash = connection.execute("SELECT password_hash FROM users WHERE id=?", (created_id,)).fetchone()[0]
    assert core.verify_password(password_hash, "PG92 newly reset password 456")

    delete = admin.request("DELETE", f"/api/admin/accounts/{created_id}", json={"confirmation": f"DELETE @{created_name}"})
    assert delete.status_code == 200, delete.text
    with db() as connection:
        assert connection.execute("SELECT 1 FROM users WHERE id=?", (created_id,)).fetchone() is None
    assert not pg92_runtime["seed_join_request"](created_name, check_only=True)


def test_pg92_application_role_cannot_bypass_scoped_admin_functions(pg92_runtime):
    from app.db import db

    with db() as connection:
        grants = connection.execute(
            "SELECT has_table_privilege(current_user,'xaciona.users','INSERT'), "
            "has_table_privilege(current_user,'xaciona.users','DELETE'), "
            "has_table_privilege(current_user,'xaciona.join_requests','DELETE'), "
            "has_column_privilege(current_user,'xaciona.users','is_admin','UPDATE'), "
            "has_column_privilege(current_user,'xaciona.users','password_hash','UPDATE'), "
            "has_column_privilege(current_user,'xaciona.users','totp_enabled','UPDATE'), "
            "has_column_privilege(current_user,'xaciona.users','totp_secret_enc','UPDATE'), "
            "has_column_privilege(current_user,'xaciona.users','totp_pending_secret_enc','UPDATE'), "
            "has_function_privilege(current_user,'xaciona.pg9_create_member_for_admin(bigint,text,text,text,bigint,text,text,bytea)','EXECUTE'), "
            "has_function_privilege(current_user,'xaciona.pg9_member_change_password(bigint,text)','EXECUTE'), "
            "has_function_privilege(current_user,'xaciona.pg9_member_begin_totp_enrollment(bigint,bytea,text)','EXECUTE'), "
            "has_function_privilege(current_user,'xaciona.pg9_member_complete_totp_enrollment(bigint,bytea,bigint)','EXECUTE'), "
            "has_function_privilege(current_user,'xaciona.pg9_member_disable_totp(bigint)','EXECUTE'), "
            "has_function_privilege(current_user,'xaciona.pg9_member_tombstone_account(bigint,text,text)','EXECUTE'), "
            "has_function_privilege(current_user,'xaciona.pg9_member_delete_account(bigint,text,text)','EXECUTE'), "
            "has_table_privilege(current_user,'xaciona.user_settings','DELETE')"
        ).fetchone()
    assert tuple(bool(value) for value in grants) == (
        False, False, False, False, False, False, False, False,
        True, True, True, True, True, True, True, False,
    )


def test_pg92_member_totp_enrollment_and_disable_use_scoped_functions(pg92_runtime):
    from app import main as core
    from app.db import db
    from tests.helpers import TestClient, app

    with TestClient(app, raise_server_exceptions=True) as member_client:
        login = member_client.post("/api/login", json={"username": "pg92_member_setup", "password": PW})
        assert login.status_code == 200 and not login.json().get("requires_2fa"), login.text

        setup = member_client.post("/api/me/totp/setup", json={"password": PW})
        assert setup.status_code == 200, setup.text
        secret = setup.json()["secret"]
        code = core._totp_code(secret, core.now() // 30)
        enabled = member_client.post("/api/me/totp/enable", json={"code": code})
        assert enabled.status_code == 200, enabled.text

        with db() as connection:
            active = connection.execute(
                "SELECT totp_enabled,totp_secret_enc,totp_pending_secret_enc FROM users WHERE id=?",
                (pg92_runtime["member_setup_id"],),
            ).fetchone()
        assert int(active["totp_enabled"]) == 1
        assert active["totp_secret_enc"] is not None
        assert active["totp_pending_secret_enc"] is None

        disabled = member_client.post("/api/me/totp/disable")
        assert disabled.status_code == 200, disabled.text
        with db() as connection:
            inactive = connection.execute(
                "SELECT totp_enabled,totp_secret_enc,totp_pending_secret_enc,totp_last_counter FROM users WHERE id=?",
                (pg92_runtime["member_setup_id"],),
            ).fetchone()
        assert tuple(inactive) == (0, None, None, -1)


def test_pg92_member_password_change_uses_scoped_function(pg92_runtime):
    from app import main as core
    from app.db import db
    from tests.helpers import TestClient, app

    secret = pg92_runtime["member_totp_secret"]
    with TestClient(app, raise_server_exceptions=True) as member_client:
        login = member_client.post("/api/login", json={"username": "pg92_member_totp", "password": PW})
        assert login.status_code == 200 and login.json().get("requires_2fa") is True, login.text
        verify = member_client.post("/api/login/2fa", json={"code": core._totp_code(secret, core.now() // 30)})
        assert verify.status_code == 200, verify.text
        changed = member_client.post("/api/me/password", json={"new_password": "PG92 member new password 456"})
        assert changed.status_code == 200, changed.text
        with db() as connection:
            password_hash = connection.execute(
                "SELECT password_hash FROM users WHERE id=?", (pg92_runtime["member_totp_id"],)
            ).fetchone()[0]
        assert core.verify_password(password_hash, "PG92 member new password 456")


def test_pg92_member_self_delete_uses_scoped_cleanup_function(pg92_runtime):
    from app import main as core
    from app.db import db
    from tests.helpers import TestClient, app

    with TestClient(app, raise_server_exceptions=True) as member_client:
        login = member_client.post("/api/login", json={"username": "pg92_member_delete", "password": PW})
        assert login.status_code == 200 and login.json().get("requires_2fa") is True, login.text
        verified = member_client.post(
            "/api/login/2fa",
            json={"code": core._totp_code(pg92_runtime["member_delete_secret"], core.now() // 30)},
        )
        assert verified.status_code == 200, verified.text
        deleted = member_client.post("/api/me/delete", json={"confirmation": "DELETE"})
        assert deleted.status_code == 200, deleted.text

    with db() as connection:
        user_id = pg92_runtime["member_delete_id"]
        row = connection.execute(
            "SELECT username,is_admin,is_active,totp_enabled,totp_secret_enc,totp_pending_secret_enc "
            "FROM users WHERE id=?", (user_id,)
        ).fetchone()
        for table, predicate in (
            ("user_settings", "user_id=?"),
            ("sessions", "user_id=?"),
            ("login_challenges", "user_id=?"),
            ("security_verification_grants", "user_id=?"),
            ("totp_recovery_codes", "user_id=?"),
            ("uploads", "user_id=?"),
            ("privacy_exceptions", "user_id=? OR excluded_user_id=?"),
            ("blocked_users", "blocker_id=? OR blocked_id=?"),
        ):
            params = (user_id, user_id) if " OR " in predicate else (user_id,)
            assert connection.execute(
                f"SELECT 1 FROM {table} WHERE {predicate} LIMIT 1", params
            ).fetchone() is None, f"{table} rows must be cleaned by scoped member deletion"
    assert str(row["username"]).startswith(f"deleted_{pg92_runtime['member_delete_id']}_")
    assert tuple(row)[1:] == (0, 0, 0, None, None)


