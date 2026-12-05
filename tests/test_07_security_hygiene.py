"""Regression checks for SQL safety, credential hygiene, and session cleanup."""
from __future__ import annotations

import asyncio
import ast
import re
from pathlib import Path
import sqlite3

import pytest

from app.hub import Hub
from app.sql import update_allowlisted_row
from app.security import verify_password

ROOT = Path(__file__).resolve().parents[1]


def test_allowlisted_sql_updates_bind_values_and_reject_identifiers():
    connection = sqlite3.connect(":memory:")
    connection.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, display_name TEXT, bio TEXT)")
    connection.execute("INSERT INTO users (id, display_name, bio) VALUES (1, 'Before', '')")

    update_allowlisted_row(
        connection,
        "users",
        {"display_name": "Injected value'; DROP TABLE users; --"},
        where_column="id",
        where_value=1,
    )
    assert connection.execute("SELECT display_name FROM users WHERE id=1").fetchone()[0] == "Injected value'; DROP TABLE users; --"

    with pytest.raises(ValueError):
        update_allowlisted_row(
            connection,
            "users",
            {"display_name; DROP TABLE users; --": "bad"},
            where_column="id",
            where_value=1,
        )
    with pytest.raises(ValueError):
        update_allowlisted_row(
            connection,
            "users",
            {"display_name": "bad"},
            where_column="id OR 1=1",
            where_value=1,
        )
    assert connection.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1
    connection.close()


def test_unknown_user_dummy_hash_does_not_use_a_fixed_placeholder_password():
    assert verify_password(None, "not-a-real-password") is False


class FakeWebSocket:
    def __init__(self):
        self.sent = []
        self.closed = False
        self.close_code = None
        self.close_reason = None

    async def send_json(self, payload):
        self.sent.append(payload)

    async def close(self, code=1000, reason=None):
        self.closed = True
        self.close_code = code
        self.close_reason = reason


def test_hub_disconnects_only_the_revoked_session_and_reuses_cleanup_logic():
    async def scenario():
        hub = Hub()
        first = FakeWebSocket()
        second = FakeWebSocket()
        await hub.add(42, "session-a", first)
        await hub.add(42, "session-b", second)

        await hub.kick_session("session-a")
        assert first.closed is True
        assert second.closed is False
        assert hub.online_ids() == [42]

        await hub.kick_user(42)
        assert second.closed is True
        assert hub.online_ids() == []
        assert not hub.socket_sessions
        assert not hub.session_conns

    asyncio.run(scenario())


def test_production_python_contains_no_fstring_sql_execute_calls():
    pattern = re.compile(r"\.execute\(\s*f[\"']|\.executemany\(\s*f[\"']|executescript\(\s*f[\"']")
    offenders = []
    for source in (ROOT / "app").rglob("*.py"):
        text = source.read_text(encoding="utf-8")
        if pattern.search(text):
            offenders.append(str(source.relative_to(ROOT)))
    assert offenders == []


def test_application_source_modules_stay_below_500_lines():
    source_extensions = {".py", ".js", ".css"}
    offenders = []
    for source in (ROOT / "app").rglob("*"):
        if source.is_file() and source.suffix in source_extensions:
            line_count = len(source.read_text(encoding="utf-8").splitlines())
            if line_count > 500:
                offenders.append((str(source.relative_to(ROOT)), line_count))
    assert offenders == []


def test_application_has_no_literal_secret_assignments():
    pattern = re.compile(
        r"\b(?:SECRET_KEY|API_KEY|API_SECRET|JWT_SECRET|PRIVATE_KEY|ENCRYPTION_KEY)\s*=\s*"
        r"(?:b|r)?([\"'])(.{12,}?)\1",
        re.IGNORECASE,
    )
    offenders = []
    for source in (ROOT / "app").rglob("*.py"):
        if pattern.search(source.read_text(encoding="utf-8")):
            offenders.append(str(source.relative_to(ROOT)))
    assert offenders == []


def test_application_has_no_duplicate_top_level_function_definitions():
    definitions = {}
    duplicates = []
    for source in (ROOT / "app").rglob("*.py"):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name in definitions:
                    duplicates.append((node.name, definitions[node.name], f"{source}:{node.lineno}"))
                else:
                    definitions[node.name] = f"{source}:{node.lineno}"
    assert duplicates == []
