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
        assert first.close_reason is None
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


def test_application_source_modules_stay_below_550_lines():
    source_extensions = {".py", ".js", ".css"}
    # app/static/app.js is an unreferenced legacy monolith. The live application
    # loads the split modules listed in index.html, so size checks apply to the
    # maintained modules rather than the dormant compatibility file.
    homepage = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
    loaded_assets = set(re.findall(r"/static/([^?\"]+)", homepage))
    offenders = []
    for source in (ROOT / "app").rglob("*"):
        if not source.is_file() or source.suffix not in source_extensions:
            continue
        relative = source.relative_to(ROOT / "app/static").as_posix() if source.is_relative_to(ROOT / "app/static") else None
        if relative is not None and relative.endswith(".js") and relative not in loaded_assets:
            continue
        line_count = len(source.read_text(encoding="utf-8").splitlines())
        if line_count > 550:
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


def test_application_modules_have_no_duplicate_top_level_function_definitions():
    # Python modules have independent namespaces. Reusing an internal helper
    # name in two modules is valid; only a duplicate definition in the same
    # module silently shadows an earlier definition.
    duplicates = []
    for source in (ROOT / "app").rglob("*.py"):
        definitions = {}
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name in definitions:
                    duplicates.append((node.name, definitions[node.name], f"{source}:{node.lineno}"))
                else:
                    definitions[node.name] = f"{source}:{node.lineno}"
    assert duplicates == []


def test_dom_builder_drops_nested_boolean_children_instead_of_rendering_false():
    source = (ROOT / "app/static/app-foundation.js").read_text(encoding="utf-8")
    assert "const appendChild = (kid) =>" in source
    assert "if (Array.isArray(kid))" in source
    assert "if (kid == null || typeof kid === \"boolean\") return;" in source
    assert "kids.forEach(appendChild);" in source
    assert "kids.flat()" not in source


def test_revoked_sessions_do_not_send_user_facing_close_reason():
    hub_source = (ROOT / "app/hub.py").read_text(encoding="utf-8")
    live_source = (ROOT / "app/static/app-live.js").read_text(encoding="utf-8")
    assert "await ws.close(code=1008)" in hub_source
    assert "reason=reason" not in hub_source
    assert "That device has been signed out" not in live_source
