"""Live PostgreSQL acceptance checks for PG-3.9.5, PG-3.9.6 and PG-3.9.7.

This is a controlled runtime harness, not a unit-test fixture. It connects only
through the configured xaciona_app role to the isolated xaciona_pg39_test DB.
It creates disposable test users/conversations/polls and removes those fixtures
on completion. It never modifies frontend assets or the existing administrator
TOTP enrollment/recovery codes.
"""
from __future__ import annotations

import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(os.environ.get("XACIONA_PG39_PROJECT_ROOT", "")).resolve()
if not PROJECT_ROOT.is_dir():
    raise SystemExit("XACIONA_PG39_PROJECT_ROOT must point to the project root")
sys.path.insert(0, str(PROJECT_ROOT))

from app import main as core  # noqa: E402
from app.database.config import load_database_settings  # noqa: E402
from app.audit import verify_chain  # noqa: E402
from tests.helpers import TestClient, _next  # noqa: E402

EXPECTED_DATABASE = "xaciona_pg39_test"
EXPECTED_ROLE = "xaciona_app"
TEST_DATA_DIR = Path(os.environ.get("XACIONACHAT_DATA", "")).resolve()
ADMIN_USERNAME = os.environ.get("XACIONA_PG39_ADMIN_USERNAME", "").strip()
ADMIN_PASSWORD = os.environ.get("XACIONA_PG39_ADMIN_PASSWORD", "")
REPORT_PATH_RAW = os.environ.get("XACIONA_PG39_REPORT", "").strip()
REPORT_PATH = Path(REPORT_PATH_RAW).resolve() if REPORT_PATH_RAW else None

RUN_ID = uuid.uuid4().hex[:10]
TEST_PASSWORDS = {
    "a": uuid.uuid4().hex + "-A9!",
    "b": uuid.uuid4().hex + "-B9!",
    "outsider": uuid.uuid4().hex + "-O9!",
}
TEST_USERS: dict[str, dict[str, Any]] = {}
TEST_CLIENTS: list[TestClient] = []
TEST_GROUP_NAME = f"PG39-Runtime-567-{RUN_ID}"
TEST_GROUP_ID: int | None = None
CLEANUP_DONE = False
RESULTS: dict[str, Any] = {
    "run_id": RUN_ID,
    "database": EXPECTED_DATABASE,
    "runtime_role": EXPECTED_ROLE,
    "stages": {
        "PG-3.9.5": {"status": "not_run", "checks": []},
        "PG-3.9.6": {"status": "not_run", "checks": []},
        "PG-3.9.7": {"status": "not_run", "checks": []},
    },
    "cleanup": {"status": "not_run"},
}


def emit(message: str) -> None:
    print(message, flush=True)


def require(condition: Any, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def passed(stage: str, check: str, detail: str | None = None) -> None:
    item: dict[str, Any] = {"name": check, "status": "passed"}
    if detail:
        item["detail"] = detail
    RESULTS["stages"][stage]["checks"].append(item)
    suffix = f" — {detail}" if detail else ""
    emit(f"   PASS: {check}{suffix}")


def stage_start(stage: str, title: str) -> None:
    RESULTS["stages"][stage]["status"] = "running"
    emit(f"\n=== {stage}: {title} ===")


def stage_done(stage: str) -> None:
    RESULTS["stages"][stage]["status"] = "passed"
    emit(f"=== {stage}: PASSED ===")


def get_user_row(user_id: int):
    with core.db() as conn:
        return conn.execute(
            "SELECT id,username,is_admin,is_active,totp_enabled,totp_secret_enc,totp_last_counter "
            "FROM users WHERE id=?",
            (user_id,),
        ).fetchone()


def next_totp_code(user_id: int, timeout_seconds: int = 70) -> str:
    """Return a fresh code whose counter the server will accept exactly once."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        row = get_user_row(user_id)
        require(row is not None and bool(row["totp_enabled"]) and row["totp_secret_enc"],
                "Administrator TOTP enrollment is not available")
        secret = core._totp_fernet().decrypt(bytes(row["totp_secret_enc"])).decode("ascii")
        current = core.now() // 30
        last_counter = int(row["totp_last_counter"] if row["totp_last_counter"] is not None else -1)
        # The verifier accepts only the current, previous or next counter,
        # and rejects every counter <= the stored replay-protection counter.
        # Wait for the next time-step if all three accepted counters have
        # already been consumed; never return a counter outside this window.
        for counter in (current, current + 1, current - 1):
            if 0 <= counter <= current + 1 and counter > last_counter:
                return core._totp_code(secret, counter)
        time.sleep(0.4)
    raise TimeoutError("Could not obtain a fresh administrator TOTP counter within 70 seconds")


def login_admin(client: TestClient) -> dict[str, Any]:
    require(ADMIN_USERNAME and ADMIN_PASSWORD,
            "DPAPI administrator username/password were not provided to the runtime harness")
    response = client.post(
        "/api/login",
        json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
    )
    require(response.status_code == 200, f"Administrator password login failed: HTTP {response.status_code}")
    payload = response.json()
    if payload.get("requires_2fa"):
        pending = client.cookies.get(core.TOTP_CHALLENGE_COOKIE)
        require(bool(pending), "Administrator login did not issue a TOTP challenge cookie")
        # Resolve the administrator ID by username without disclosing account
        # credentials or the encrypted authenticator seed.
        with core.db() as conn:
            row = conn.execute("SELECT id FROM users WHERE lower(username)=lower(?)", (ADMIN_USERNAME,)).fetchone()
        require(row is not None, "Configured administrator account was not found")
        second_factor = client.post("/api/login/2fa", json={"code": next_totp_code(int(row["id"]))})
        require(second_factor.status_code == 200,
                f"Administrator TOTP login failed: HTTP {second_factor.status_code}")
        payload = second_factor.json()
    require(client.cookies.get(core.COOKIE), "Administrator login did not establish a session cookie")
    me = client.get("/api/me")
    require(me.status_code == 200 and bool(me.json().get("is_admin")),
            "Authenticated account is not the expected administrator")
    return me.json()


def issue_admin_group_grant(client: TestClient, admin_id: int) -> str:
    response = client.post(
        "/api/me/security/verify",
        json={
            "password": ADMIN_PASSWORD,
            "action_scope": "admin.group.create",
            "code": next_totp_code(admin_id),
        },
    )
    require(response.status_code == 200,
            f"Fresh password+TOTP verification for group creation failed: HTTP {response.status_code}")
    token = response.json().get("grant")
    require(bool(token), "Step-up endpoint did not return a grant")
    return str(token)


def create_test_users() -> None:
    from app.chat_services import create_user

    with core.db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for label, short in (("a", "a"), ("b", "b"), ("outsider", "o")):
            username = f"pg39_{short}_{RUN_ID}"
            user_id = create_user(
                conn,
                username,
                TEST_PASSWORDS[label],
                f"PG39 Stage Test {short.upper()}",
                is_admin=False,
            )
            TEST_USERS[label] = {"id": int(user_id), "username": username}
    emit("Disposable backend test accounts created.")


def login_user(label: str) -> TestClient:
    identity = TEST_USERS[label]
    client = TestClient(core.app)
    TEST_CLIENTS.append(client)
    response = client.post(
        "/api/login",
        json={"username": identity["username"], "password": TEST_PASSWORDS[label]},
    )
    require(response.status_code == 200 and not response.json().get("requires_2fa"),
            f"Test account {label} login failed: HTTP {response.status_code}")
    require(client.cookies.get(core.COOKIE), f"Test account {label} did not receive a session cookie")
    me = client.get("/api/me")
    require(me.status_code == 200 and int(me.json()["id"]) == identity["id"],
            f"Test account {label} identity verification failed")
    return client


def cookie_header(client: TestClient) -> dict[str, str]:
    token = client.cookies.get(core.COOKIE)
    csrf = client.cookies.get(core.CSRF_COOKIE)
    require(bool(token), "Cannot build a cookie header without a session token")
    require(bool(csrf), "Cannot build a WebSocket cookie header without its session CSRF token")
    return {"Cookie": f"{core.COOKIE}={token}; {core.CSRF_COOKIE}={csrf}"}


def stage_395(user_a1: TestClient, user_b: TestClient) -> tuple[str, str]:
    stage = "PG-3.9.5"
    stage_start(stage, "Sessions")

    user_a2 = login_user("a")
    user_a3 = login_user("a")
    user_a4 = login_user("a")

    sessions_response = user_a1.get("/api/me/sessions")
    require(sessions_response.status_code == 200, "Session listing failed")
    sessions = sessions_response.json()
    require(len(sessions) == 4, f"Expected four active sessions for test account A, found {len(sessions)}")
    require(sum(bool(item["is_current"]) for item in sessions) == 1,
            "Exactly one session must be marked current for the listing client")
    require(all("token_hash" not in item and "user_agent" not in item for item in sessions),
            "Session listing exposed internal token/session metadata")
    require(sessions_response.headers.get("cache-control") == "no-store",
            "Session listing must be no-store")
    passed(stage, "Login creates persistent, owner-scoped sessions", f"{len(sessions)} active sessions")

    user_b_sessions_response = user_b.get("/api/me/sessions")
    require(user_b_sessions_response.status_code == 200, "Second account session listing failed")
    user_b_sessions = user_b_sessions_response.json()
    require(bool(user_b_sessions), "Second account has no active session to use for the ownership check")
    session_b = user_b_sessions[0]
    foreign = user_a1.delete(f"/api/me/sessions/{session_b['session_id']}")
    require(foreign.status_code == 404, "A user could revoke another user's session")

    with core.db() as conn:
        a2_session_id = conn.execute(
            "SELECT session_id FROM sessions WHERE token_hash=?",
            (core.hash_token(user_a2.cookies.get(core.COOKIE)),),
        ).fetchone()[0]
    revoke = user_a1.delete(f"/api/me/sessions/{a2_session_id}")
    require(revoke.status_code == 200 and revoke.json().get("is_current") is False,
            "Revoking another session did not succeed")
    require(user_a2.get("/api/me").status_code == 401,
            "Revoked session remained authenticated")
    require(user_a1.get("/api/me").status_code == 200,
            "Revoking a remote session incorrectly revoked the current session")
    passed(stage, "Session revocation and cross-account isolation")

    logout_token = str(user_a3.cookies.get(core.COOKIE) or "")
    logout_csrf = str(user_a3.cookies.get(core.CSRF_COOKIE) or "")
    require(bool(logout_token), "Logout test session token is unavailable")
    logout = user_a3.post("/api/logout")
    require(logout.status_code == 200, f"Logout failed: HTTP {logout.status_code}")
    # Re-submit the original cookie after the client processed Set-Cookie
    # deletion. This proves server-side revocation, not merely client cleanup.
    original_cookie_headers = {"Cookie": f"{core.COOKIE}={logout_token}"}
    if logout_csrf:
        original_cookie_headers["Cookie"] += f"; {core.CSRF_COOKIE}={logout_csrf}"
    require(user_a3.get("/api/me", headers=original_cookie_headers).status_code == 401,
            "Logged-out session token remained valid on the server")
    passed(stage, "Logout revokes the server-side session")

    expired_token = user_a4.cookies.get(core.COOKIE)
    expired_hash = core.hash_token(expired_token)
    with core.db() as conn:
        changed = conn.execute(
            "UPDATE sessions SET expires_at=? WHERE token_hash=?",
            (core.now() - 1, expired_hash),
        )
        require(changed.rowcount == 1, "Could not mark the disposable session expired")
    require(user_a4.get("/api/me").status_code == 401,
            "Expired session remained authenticated")
    passed(stage, "Expired sessions are rejected by the database-backed authenticator")

    # Persist the one surviving session token for the post-lifespan restart test.
    survivor_token = str(user_a1.cookies.get(core.COOKIE))
    survivor_csrf = str(user_a1.cookies.get(core.CSRF_COOKIE) or "")
    require(bool(survivor_token), "Surviving session token is unavailable")
    passed(stage, "Session persistence fixture captured for application restart")

    RESULTS["stages"][stage]["status"] = "awaiting_restart"
    emit("=== PG-3.9.5 initial session checks passed; restart-persistence acceptance pending ===")
    return survivor_token, survivor_csrf


def stage_396(
    lifecycle_client: TestClient,
    user_a: TestClient,
    user_b: TestClient,
    outsider: TestClient,
) -> int:
    stage = "PG-3.9.6"
    stage_start(stage, "Messaging and conversations")

    a_id = int(TEST_USERS["a"]["id"])
    b_id = int(TEST_USERS["b"]["id"])
    first = user_a.post("/api/dm", json={"user_id": b_id})
    require(first.status_code == 200, f"Direct conversation creation failed: HTTP {first.status_code}")
    group_id = int(first.json()["id"])
    second = user_b.post("/api/dm", json={"user_id": a_id})
    require(second.status_code == 200 and int(second.json()["id"]) == group_id,
            "Opening the same direct conversation created a duplicate conversation")
    passed(stage, "Direct conversation creation and reuse", f"conversation id {group_id}")

    bodies = [
        f"PG39 {RUN_ID} message one",
        f"PG39 {RUN_ID} message two",
        f"PG39 {RUN_ID} message three",
    ]
    message_ids: list[int] = []
    with lifecycle_client.websocket_connect("/ws", headers=cookie_header(user_a)) as sender_ws:
        with lifecycle_client.websocket_connect("/ws", headers=cookie_header(user_b)) as recipient_ws:
            sender_ws.send_json({"type": "ping"})
            recipient_ws.send_json({"type": "ping"})
            require(_next(sender_ws, "pong")["type"] == "pong", "Sender WebSocket ping failed")
            require(_next(recipient_ws, "pong")["type"] == "pong", "Recipient WebSocket ping failed")

            for body in bodies:
                sender_ws.send_json({"type": "send", "group_id": group_id, "body": body})
                sender_event = _next(sender_ws, "message")
                recipient_event = _next(recipient_ws, "message")
                require(sender_event["message"]["body"] == body,
                        "Sender WebSocket message response did not match the sent body")
                require(recipient_event["message"]["body"] == body,
                        "Recipient did not receive the live direct message")
                require(sender_event["message"]["id"] == recipient_event["message"]["id"],
                        "Sender and recipient received different persisted message IDs")
                message_ids.append(int(sender_event["message"]["id"]))

            # Invalid reply target must fail before inserting a message row.
            sender_ws.send_json({
                "type": "send",
                "group_id": group_id,
                "body": f"PG39 {RUN_ID} invalid reply should not persist",
                "reply_to_id": 999999999999,
            })
            error_event = _next(sender_ws, "error")
            require("reply" in str(error_event.get("message", "")).lower(),
                    "Invalid reply target returned an unexpected WebSocket error")

    history_a = user_a.get(f"/api/groups/{group_id}/messages?limit=20")
    history_b = user_b.get(f"/api/groups/{group_id}/messages?limit=20")
    require(history_a.status_code == history_b.status_code == 200,
            "Conversation history could not be retrieved by both members")
    a_messages = history_a.json()["messages"]
    b_messages = history_b.json()["messages"]
    expected_ids = message_ids
    require([int(item["id"]) for item in a_messages if int(item["id"]) in expected_ids] == expected_ids,
            "Conversation history ordering or message persistence is incorrect")
    require([int(item["id"]) for item in b_messages if int(item["id"]) in expected_ids] == expected_ids,
            "The recipient cannot retrieve the persisted direct messages")
    require(not any("invalid reply should not persist" in item.get("body", "") for item in a_messages),
            "Invalid reply operation left a partial message row")
    passed(stage, "Message write, transaction failure handling and recipient visibility", "three messages persisted")

    page = user_a.get(f"/api/groups/{group_id}/messages?limit=2")
    require(page.status_code == 200 and page.json().get("has_more") is True,
            "Conversation history pagination did not report older messages")
    page_ids = [int(item["id"]) for item in page.json()["messages"]]
    require(page_ids == message_ids[-2:], "Recent message page is not correctly ordered")
    older = user_a.get(f"/api/groups/{group_id}/messages?before={page_ids[0]}&limit=2")
    require(older.status_code == 200 and [int(item["id"]) for item in older.json()["messages"]] == message_ids[:1],
            "Message cursor pagination did not return the older message")
    passed(stage, "Message history ordering and cursor pagination")

    denied = outsider.get(f"/api/groups/{group_id}/messages")
    require(denied.status_code == 404, "Non-member could read a private direct conversation")
    passed(stage, "Conversation authorization prevents non-member history access")

    stage_done(stage)
    return group_id


def stage_397(
    admin_client: TestClient,
    admin_id: int,
    user_a: TestClient,
    user_b: TestClient,
    outsider: TestClient,
) -> tuple[int, int]:
    stage = "PG-3.9.7"
    stage_start(stage, "Groups and polls")

    grant = issue_admin_group_grant(admin_client, admin_id)
    created = admin_client.post(
        "/api/groups",
        json={
            "name": TEST_GROUP_NAME,
            "kind": "chat",
            "members": [TEST_USERS["a"]["username"], TEST_USERS["b"]["username"]],
        },
        headers={"X-Xaciona-Step-Up": grant},
    )
    require(created.status_code == 200, f"Group creation failed: HTTP {created.status_code} {created.text[:300]}")
    group_id = int(created.json()["id"])
    global TEST_GROUP_ID
    TEST_GROUP_ID = group_id

    members = user_a.get(f"/api/groups/{group_id}/members")
    require(members.status_code == 200, "Group members could not be retrieved")
    member_ids = {int(row["id"]) for row in members.json()}
    require({int(TEST_USERS["a"]["id"]), int(TEST_USERS["b"]["id"]), admin_id}.issubset(member_ids),
            "Group creation did not persist the expected member set")
    require(outsider.get(f"/api/groups/{group_id}/messages").status_code == 404,
            "Non-member could access private group history")
    passed(stage, "Group creation, membership persistence and non-member access denial")

    outsider_id = int(TEST_USERS["outsider"]["id"])
    role_change = admin_client.put(
        f"/api/groups/{group_id}/members/{outsider_id}",
        json={"role": "readonly"},
    )
    require(role_change.status_code == 200, f"Adding readonly group member failed: HTTP {role_change.status_code}")
    outsider_members = outsider.get(f"/api/groups/{group_id}/members")
    require(outsider_members.status_code == 200, "Newly added group member cannot access group membership")
    outsider_role = next((row["role"] for row in outsider_members.json() if int(row["id"]) == outsider_id), None)
    require(outsider_role == "readonly", "Group membership role was not persisted")
    passed(stage, "Group membership role update and visibility")

    readonly_poll = outsider.post(
        f"/api/groups/{group_id}/polls",
        json={"question": "Read-only denial", "options": ["A", "B", "C"]},
    )
    require(readonly_poll.status_code == 403, "Readonly group member was allowed to create a poll")
    removed = admin_client.delete(f"/api/groups/{group_id}/members/{outsider_id}")
    require(removed.status_code == 200, "Group administrator could not remove a member")
    require(outsider.get(f"/api/groups/{group_id}/members").status_code == 404,
            "Removed member retained access to group membership")
    passed(stage, "Readonly authorization and membership revocation")

    # Invalid creation must not leave either a message or a poll row.
    with core.db() as conn:
        before_messages = int(conn.execute("SELECT COUNT(*) FROM messages WHERE group_id=?", (group_id,)).fetchone()[0])
        before_polls = int(conn.execute(
            "SELECT COUNT(*) FROM polls p JOIN messages m ON m.id=p.message_id WHERE m.group_id=?",
            (group_id,),
        ).fetchone()[0])
    invalid_create = user_a.post(
        f"/api/groups/{group_id}/polls",
        json={"question": "Invalid poll", "options": ["Only", "Two"]},
    )
    require(invalid_create.status_code == 422, "Poll validation accepted fewer than three options")
    with core.db() as conn:
        after_messages = int(conn.execute("SELECT COUNT(*) FROM messages WHERE group_id=?", (group_id,)).fetchone()[0])
        after_polls = int(conn.execute(
            "SELECT COUNT(*) FROM polls p JOIN messages m ON m.id=p.message_id WHERE m.group_id=?",
            (group_id,),
        ).fetchone()[0])
    require((before_messages, before_polls) == (after_messages, after_polls),
            "Rejected poll creation left a partial message or poll row")
    passed(stage, "Poll validation rejects invalid input without partial database writes")

    single = user_a.post(
        f"/api/groups/{group_id}/polls",
        json={
            "question": f"PG39 {RUN_ID} single-choice poll",
            "options": ["Alpha", "Bravo", "Charlie"],
        },
    )
    require(single.status_code == 200, f"Single-choice poll creation failed: HTTP {single.status_code}")
    single_payload = single.json()
    single_id = int(single_payload["poll_id"])
    history = user_a.get(f"/api/groups/{group_id}/messages").json()["messages"]
    single_message = next(item for item in history if int(item["id"]) == int(single_payload["message_id"]))
    options = single_message["poll"]["options"]
    option_ids = [int(item["id"]) for item in options]
    require(len(option_ids) == 3, "Poll options were not persisted")

    vote_one = user_b.post(f"/api/polls/{single_id}/vote", json={"option_ids": [option_ids[0]]})
    vote_two = user_b.post(f"/api/polls/{single_id}/vote", json={"option_ids": [option_ids[1]]})
    require(vote_one.status_code == vote_two.status_code == 200, "Single-choice voting failed")
    invalid_vote = user_b.post(
        f"/api/polls/{single_id}/vote",
        json={"option_ids": [option_ids[0], option_ids[2]]},
    )
    require(invalid_vote.status_code == 422, "Single-choice poll accepted multiple options")
    details = user_a.get(f"/api/polls/{single_id}/votes")
    require(details.status_code == 200, "Poll results could not be retrieved by a group member")
    ranked = details.json()["options"]
    by_id = {int(item["id"]): item for item in ranked}
    require(int(details.json()["total_voters"]) == 1,
            "Replacing a vote created duplicate voter records")
    require(int(by_id[option_ids[0]]["votes"]) == 0 and int(by_id[option_ids[1]]["votes"]) == 1,
            "Vote replacement or rejected vote altered the wrong option counts")
    passed(stage, "Single-choice voting, vote replacement and result aggregation")

    multi = user_a.post(
        f"/api/groups/{group_id}/polls",
        json={
            "question": f"PG39 {RUN_ID} multi-choice poll",
            "options": ["Red", "Green", "Blue"],
            "allow_multiple": True,
        },
    )
    require(multi.status_code == 200, "Multiple-choice poll creation failed")
    multi_payload = multi.json()
    multi_id = int(multi_payload["poll_id"])
    multi_message = next(
        item for item in user_a.get(f"/api/groups/{group_id}/messages").json()["messages"]
        if int(item["id"]) == int(multi_payload["message_id"])
    )
    multi_options = [int(item["id"]) for item in multi_message["poll"]["options"]]
    multi_vote = user_b.post(f"/api/polls/{multi_id}/vote", json={"option_ids": multi_options[:2]})
    require(multi_vote.status_code == 200, "Multiple-choice selection was not accepted")
    multi_results = user_a.get(f"/api/polls/{multi_id}/votes")
    require(multi_results.status_code == 200, "Multiple-choice results could not be read")
    multi_counts = {int(item["id"]): int(item["votes"]) for item in multi_results.json()["options"]}
    require(multi_counts[multi_options[0]] == 1 and multi_counts[multi_options[1]] == 1
            and multi_counts[multi_options[2]] == 0,
            "Multiple-choice vote set was not persisted accurately")
    passed(stage, "Multiple-choice vote set persistence")

    anonymous = user_a.post(
        f"/api/groups/{group_id}/polls",
        json={
            "question": f"PG39 {RUN_ID} anonymous poll",
            "options": ["Yes", "No", "Abstain"],
            "anonymous_vote": True,
        },
    )
    require(anonymous.status_code == 200, "Anonymous poll creation failed")
    anonymous_payload = anonymous.json()
    anonymous_id = int(anonymous_payload["poll_id"])
    anonymous_message = next(
        item for item in user_a.get(f"/api/groups/{group_id}/messages").json()["messages"]
        if int(item["id"]) == int(anonymous_payload["message_id"])
    )
    anonymous_option = int(anonymous_message["poll"]["options"][0]["id"])
    require(user_b.post(f"/api/polls/{anonymous_id}/vote", json={"option_ids": [anonymous_option]}).status_code == 200,
            "Voting in anonymous poll failed")
    hidden = user_a.get(f"/api/polls/{anonymous_id}/votes")
    require(hidden.status_code == 403, "Anonymous poll exposed voter identities")
    require(outsider.post(f"/api/polls/{single_id}/vote", json={"option_ids": [option_ids[0]]}).status_code == 404,
            "Non-member could vote in a private group poll")
    passed(stage, "Anonymous vote identity protection and non-member vote denial")

    stage_done(stage)
    return group_id, single_id


def cleanup_fixtures() -> None:
    global CLEANUP_DONE
    if CLEANUP_DONE:
        return
    ids = [int(item["id"]) for item in TEST_USERS.values()]
    group_ids: set[int] = set()
    if ids or TEST_GROUP_ID is not None:
        with core.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            # Delete the group only by its unique per-run name. If the API
            # returned an ID, require it to match that exact name before
            # allowing cleanup to remove the row.
            named_group = conn.execute(
                "SELECT id FROM groups WHERE name=? AND kind='chat'",
                (TEST_GROUP_NAME,),
            ).fetchone()
            if named_group is not None:
                named_group_id = int(named_group[0])
                if TEST_GROUP_ID is not None and named_group_id != int(TEST_GROUP_ID):
                    raise RuntimeError("Test-group ID/name mismatch; refusing to delete an unexpected group")
                group_ids.add(named_group_id)
            if ids:
                marks = ",".join("?" for _ in ids)
                rows = conn.execute(
                    "SELECT DISTINCT g.id FROM groups g JOIN members m ON m.group_id=g.id "
                    f"WHERE g.kind='dm' AND m.user_id IN ({marks})",
                    tuple(ids),
                ).fetchall()
                group_ids.update(int(row[0]) for row in rows)
            for group_id in sorted(group_ids):
                conn.execute("DELETE FROM groups WHERE id=?", (group_id,))
            if ids:
                marks = ",".join("?" for _ in ids)
                conn.execute(f"DELETE FROM users WHERE id IN ({marks})", tuple(ids))
    RESULTS["cleanup"] = {"status": "verification_pending", "test_users_targeted": len(ids),
                          "test_groups_targeted": len(group_ids)}
    emit("\nDisposable PG-3.9 runtime fixture deletion attempted; verifying absence.")


def verify_fixture_cleanup() -> dict[str, int]:
    """Confirm the exact disposable test users and groups no longer exist."""
    global CLEANUP_DONE
    ids = [int(item["id"]) for item in TEST_USERS.values()]
    with core.db() as conn:
        if ids:
            marks = ",".join("?" for _ in ids)
            remaining_users = int(conn.execute(
                f"SELECT COUNT(*) FROM users WHERE id IN ({marks})", tuple(ids)
            ).fetchone()[0])
            if "a" in TEST_USERS and "b" in TEST_USERS:
                first_id, second_id = sorted((int(TEST_USERS["a"]["id"]), int(TEST_USERS["b"]["id"])))
                dm_name = f"dm:{first_id}:{second_id}"
                remaining_dm_groups = int(conn.execute(
                    "SELECT COUNT(*) FROM groups WHERE kind='dm' AND name=?", (dm_name,)
                ).fetchone()[0])
            else:
                remaining_dm_groups = int(conn.execute(
                    "SELECT COUNT(DISTINCT g.id) FROM groups g "
                    "JOIN members m ON m.group_id=g.id "
                    f"WHERE g.kind='dm' AND m.user_id IN ({marks})", tuple(ids)
                ).fetchone()[0])
        else:
            remaining_users = 0
            remaining_dm_groups = 0
        remaining_named_groups = int(conn.execute(
            "SELECT COUNT(*) FROM groups WHERE name=?", (TEST_GROUP_NAME,)
        ).fetchone()[0])
    require(remaining_users == 0, "One or more disposable PG-3.9 test users remain after cleanup")
    require(remaining_dm_groups == 0, "A disposable direct-message conversation remains after cleanup")
    require(remaining_named_groups == 0, "The disposable PG-3.9 test group remains after cleanup")
    verification = {
        "remaining_test_users": remaining_users,
        "remaining_dm_groups": remaining_dm_groups,
        "remaining_named_groups": remaining_named_groups,
    }
    RESULTS["cleanup"]["status"] = "passed"
    RESULTS["cleanup"]["verification"] = verification
    CLEANUP_DONE = True
    return verification


def save_report() -> None:
    if REPORT_PATH is None:
        return
    try:
        REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
        REPORT_PATH.write_text(json.dumps(RESULTS, indent=2, sort_keys=True), encoding="utf-8")
        emit(f"Acceptance report: {REPORT_PATH}")
    except Exception as exc:  # report failures must be visible but not hide the test result
        emit(f"WARNING: Could not write acceptance report: {type(exc).__name__}: {exc}")


def main() -> int:
    settings = load_database_settings()
    require(settings.backend == "postgresql", "Configured backend is not PostgreSQL")
    require(settings.postgres_database == EXPECTED_DATABASE, "Refusing to test a non-PG-3.9 database")
    require(settings.postgres_user == EXPECTED_ROLE, "Refusing to run as anything except xaciona_app")
    require(settings.postgres_host == "127.0.0.1" and settings.postgres_port == 5432,
            "Unexpected PostgreSQL host or port")
    require(TEST_DATA_DIR == settings.data_dir.resolve(), "PG-3.9 test data directory does not match DB settings")
    require(TEST_DATA_DIR.name == "PG39-TestData", "Unexpected PG-3.9 isolated data directory")
    require(ADMIN_USERNAME and ADMIN_PASSWORD, "Administrator DPAPI credentials are unavailable")

    emit("============================================")
    emit(" XACIONA PG-3.9.5 / 3.9.6 / 3.9.7 ACCEPTANCE")
    emit("============================================")
    emit(f"Backend:       {settings.backend}")
    emit(f"Database:      {settings.postgres_database}")
    emit(f"Runtime role:  {settings.postgres_user}")
    emit(f"Data directory:{settings.data_dir}")
    emit(f"Run ID:        {RUN_ID}")
    emit("Frontend:      untouched (backend-only runtime checks)")

    admin_client: TestClient | None = None
    user_a: TestClient | None = None
    user_b: TestClient | None = None
    outsider: TestClient | None = None
    persisted_token = ""
    persisted_csrf = ""
    admin_id: int | None = None

    try:
        # This outer TestClient owns the FastAPI lifespan for the first pass.
        with TestClient(core.app) as lifecycle_client:
            admin_client = lifecycle_client
            admin = login_admin(admin_client)
            admin_id = int(admin["id"])
            emit("Administrator authenticated using the existing password and TOTP enrollment.")

            create_test_users()
            user_a = login_user("a")
            user_b = login_user("b")
            outsider = login_user("outsider")

            persisted_token, persisted_csrf = stage_395(user_a, user_b)
            stage_396(lifecycle_client, user_a, user_b, outsider)
            stage_397(admin_client, admin_id, user_a, user_b, outsider)

            admin_logout = admin_client.post("/api/logout")
            require(admin_logout.status_code == 200, "Could not close the temporary administrator test session")
            passed("PG-3.9.7", "Temporary administrator test session closed")

        # The prior TestClient has now completed the FastAPI shutdown hook and
        # closed the PostgreSQL pool. A new TestClient models an application
        # restart and proves the saved session is database-persistent.
        emit("\n=== PG-3.9.5 RESTART PERSISTENCE CHECK ===")
        RESULTS["stages"]["PG-3.9.5"]["status"] = "running"
        with TestClient(core.app) as restarted:
            headers = {"Cookie": f"{core.COOKIE}={persisted_token}"}
            if persisted_csrf:
                headers["Cookie"] += f"; {core.CSRF_COOKIE}={persisted_csrf}"
            after_restart = restarted.get("/api/me", headers=headers)
            require(after_restart.status_code == 200,
                    f"Persisted session failed after FastAPI restart: HTTP {after_restart.status_code}")
            require(int(after_restart.json()["id"]) == int(TEST_USERS["a"]["id"]),
                    "Restarted session authenticated as the wrong user")
            passed("PG-3.9.5", "Session remains valid across FastAPI shutdown and restart")

            signed_out = restarted.post("/api/logout", headers=headers)
            require(signed_out.status_code == 200, "Could not logout the persisted session after restart")
            require(restarted.get("/api/me", headers=headers).status_code == 401,
                    "Persisted session remained valid after logout")
            passed("PG-3.9.5", "Session logout works after application restart")
            stage_done("PG-3.9.5")

            # Remove only the uniquely named users, their disposable DM, and
            # the one uniquely named group. The existing admin, General group,
            # audit history, rate-limit state and security keys are preserved.
            cleanup_fixtures()
            cleanup_verification = verify_fixture_cleanup()
            with core.db() as conn:
                audit = verify_chain(conn)
            require(audit.get("status") == "verified",
                    f"Audit chain failed verification after fixture cleanup: {audit.get('reason')}")
            passed("PG-3.9.7", "Disposable fixture cleanup preserves audit-chain integrity",
                   f"{audit.get('checked_events', 0)} post-checkpoint events checked")

        for stage in ("PG-3.9.5", "PG-3.9.6", "PG-3.9.7"):
            if RESULTS["stages"][stage]["status"] == "not_run":
                RESULTS["stages"][stage]["status"] = "blocked"

        emit("\n============================================")
        emit(" PG-3.9.5 / 3.9.6 / 3.9.7: ALL PASSED")
        emit("============================================")
        RESULTS["overall_status"] = "passed"
        return 0

    except Exception as exc:
        RESULTS["overall_status"] = "failed"
        failed_stage = next((name for name, info in RESULTS["stages"].items()
                             if info["status"] == "running"), None)
        if failed_stage is None:
            # PG-3.9.5 remains active while its restart-persistence check is pending.
            failed_stage = next((name for name, info in RESULTS["stages"].items()
                                 if info["status"] == "awaiting_restart"), None)
        if failed_stage:
            RESULTS["stages"][failed_stage]["status"] = "failed"
            RESULTS["stages"][failed_stage]["error"] = f"{type(exc).__name__}: {exc}"
        emit(f"\nFAIL: {type(exc).__name__}: {exc}")
        raise
    finally:
        try:
            cleanup_fixtures()
            if not CLEANUP_DONE:
                verify_fixture_cleanup()
        except Exception as cleanup_error:
            RESULTS["cleanup"] = {
                "status": "failed",
                "error": f"{type(cleanup_error).__name__}: {cleanup_error}",
            }
            RESULTS["overall_status"] = "failed"
            emit(f"CLEANUP FAILURE: {type(cleanup_error).__name__}: {cleanup_error}")
        for client in TEST_CLIENTS:
            try:
                client.close()
            except Exception:
                pass
        # When a stage fails before the planned restart, the TestClient lifespan
        # has already closed the original pool. Fixture cleanup above can open a
        # fresh backend/pool outside that lifespan. Close the backend explicitly
        # so its worker threads are not left for Python interpreter finalization.
        try:
            core.close_database_backend()
        except Exception as backend_close_error:
            RESULTS["cleanup"]["backend_close_error"] = (
                f"{type(backend_close_error).__name__}: {backend_close_error}"
            )
            RESULTS["cleanup"]["status"] = "failed"
            RESULTS["overall_status"] = "failed"
            emit(f"DATABASE BACKEND CLOSE FAILURE: {type(backend_close_error).__name__}: {backend_close_error}")
        save_report()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit(1)
