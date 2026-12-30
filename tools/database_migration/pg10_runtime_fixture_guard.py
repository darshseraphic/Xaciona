"""Opt-in synthetic-only selection for representative-data runtime probes.

The operator must provision a uniquely named fixture on the disposable target
after the relevant migration phase. No fixture is created or removed here.
"""
from __future__ import annotations

import os
import re

from .pg10_rehearsal import TARGET


class FixtureGuardError(RuntimeError):
    pass


def _require(condition: bool) -> None:
    if not condition:
        raise FixtureGuardError("Representative runtime requires a verified disposable target and synthetic fixture.")


def fixture_marker(connection) -> str | None:
    mode = os.environ.get("XACIONA_WP6_REPRESENTATIVE", "")
    marker = os.environ.get("XACIONA_WP6_SYNTHETIC_FIXTURE", "")
    if not mode and not marker:
        return None
    _require(mode == "1" and bool(re.fullmatch(r"[0-9a-f]{24}", marker)))
    _require(not any(value and ("WEBHOOK" in key.upper() or key.upper().startswith("XACIONA_PG94_")
                               or key.upper().startswith("PG94_ALERT_"))
                     for key, value in os.environ.items()))
    system_id = os.environ.get("XACIONA_WP6_TARGET_SYSTEM_ID", "")
    port = os.environ.get("XACIONA_WP6_TARGET_PORT", "")
    database = os.environ.get("XACIONA_WP6_TARGET_DATABASE", "")
    _require(bool(TARGET.fullmatch(database)) and system_id.isdecimal()
             and port.isdecimal() and 1 <= int(port) <= 65535)
    row = connection.execute(
        "SELECT current_database() AS db,session_user AS session_role,current_user AS effective_role,"
        "host(inet_server_addr()) AS host,inet_server_port() AS port,"
        "(SELECT system_identifier::text FROM pg_control_system()) AS system_id,"
        "current_setting('transaction_read_only') AS read_only"
    ).fetchone()
    _require(row and row["db"] == database and row["session_role"] == "xaciona_migrator"
             and row["effective_role"] == "xaciona_owner" and row["host"] == "127.0.0.1"
             and row["port"] == int(port) and row["system_id"] == system_id
             and row["read_only"] == "off")
    # PostgreSQL can hide this backend's statistics after SET ROLE to the
    # non-login owner. Read TLS as the authenticated session role, then restore
    # the transaction-local owner role before any fixture queries.
    connection.execute("SET LOCAL ROLE NONE")
    try:
        tls = connection.execute("SELECT ssl AS tls FROM pg_catalog.pg_stat_ssl WHERE pid=pg_backend_pid()").fetchone()
    finally:
        connection.execute("SET LOCAL ROLE xaciona_owner")
    _require(tls and tls["tls"] is True)
    return marker


def _user(connection, marker: str, suffix: str) -> int:
    row = connection.execute("SELECT id,is_active,is_admin FROM xaciona.users WHERE username=?",
                             ("wp6_" + marker + "_" + suffix,)).fetchone()
    _require(row and bool(row["is_active"]) and not bool(row["is_admin"]))
    return int(row["id"])


def account_fixture(connection) -> int | None:
    marker = fixture_marker(connection)
    return None if marker is None else _user(connection, marker, "a")


def conversation_fixture(connection) -> tuple[int, int, int, int] | None:
    marker = fixture_marker(connection)
    if marker is None:
        return None
    sender, recipient, outsider = (_user(connection, marker, suffix) for suffix in ("a", "b", "c"))
    group = connection.execute("SELECT id,kind FROM xaciona.groups WHERE name=?",
                               ("wp6_" + marker,)).fetchone()
    _require(group and group["kind"] == "chat")
    group_id = int(group["id"])
    members = connection.execute("SELECT user_id,role FROM xaciona.members WHERE group_id=?", (group_id,)).fetchall()
    _require(len(members) == 2 and {(int(m["user_id"]), m["role"]) for m in members}
             == {(sender, "admin"), (recipient, "member")})
    memberships = connection.execute(
        "SELECT group_id,user_id FROM xaciona.members WHERE user_id IN (?,?,?)",
        (sender, recipient, outsider)).fetchall()
    _require(len(memberships) == 2 and {(int(m["group_id"]), int(m["user_id"])) for m in memberships}
             == {(group_id, sender), (group_id, recipient)})
    blocked = connection.execute(
        "SELECT count(*) AS n FROM xaciona.blocked_users WHERE "
        "(blocker_id=? AND blocked_id IN (?,?)) OR (blocked_id=? AND blocker_id IN (?,?))",
        (sender, recipient, outsider, sender, recipient, outsider)).fetchone()
    _require(blocked and int(blocked["n"]) == 0)
    return group_id, sender, recipient, outsider
