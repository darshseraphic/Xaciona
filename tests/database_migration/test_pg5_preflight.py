from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.database.backends.sqlite_schema import SCHEMA
from tools.database_migration.pg5_preflight import (
    PG5PreflightError,
    _inspect_source,
    open_source_readonly,
)

MESSAGE_ADDITIVE_COLUMNS = (
    ("reply_to_id", "INTEGER REFERENCES messages(id) ON DELETE SET NULL"),
    ("deleted_for_everyone", "INTEGER NOT NULL DEFAULT 0"),
    ("forwarded_from_id", "INTEGER"),
    ("pinned_at", "INTEGER"),
    ("pinned_by_id", "INTEGER REFERENCES users(id) ON DELETE SET NULL"),
    ("moderation_label", "TEXT"),
    ("attachment_name", "TEXT"),
    ("attachment_mime", "TEXT"),
    ("deleted_by_user_id", "INTEGER REFERENCES users(id) ON DELETE SET NULL"),
    ("message_deleted_at", "INTEGER"),
    ("message_deleted_by_user_id", "INTEGER REFERENCES users(id) ON DELETE SET NULL"),
    ("message_deleted_by_username", "TEXT"),
)


@pytest.fixture
def source_db(tmp_path: Path) -> Path:
    path = tmp_path / "officechat.db"
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA foreign_keys=ON")
    connection.executescript(SCHEMA)
    existing_message_columns = {row[1] for row in connection.execute("PRAGMA table_info(messages)")}
    for name, sql_type in MESSAGE_ADDITIVE_COLUMNS:
        if name not in existing_message_columns:
            connection.execute(f"ALTER TABLE messages ADD COLUMN {name} {sql_type}")
    connection.execute(
        "INSERT INTO users (id,username,display_name,password_hash,is_admin,is_active,created_at) "
        "VALUES (1,'alice','Alice','argon2id$test',1,1,100),(2,'bob','Bob','argon2id$test',0,1,101)"
    )
    connection.execute(
        "INSERT INTO groups (id,name,kind,created_by,created_at) VALUES (10,'dm:1:2','dm',1,100)"
    )
    connection.executemany(
        "INSERT INTO members (group_id,user_id,role) VALUES (?,?,?)",
        [(10, 1, "admin"), (10, 2, "member")],
    )
    connection.execute(
        "INSERT INTO files (id,group_id,uploader_id,name,size,mime,created_at) VALUES ('f1',10,1,'a.txt',5,'text/plain',102)"
    )
    connection.execute(
        "INSERT INTO messages (id,group_id,user_id,body,file_id,created_at,expires_at) "
        "VALUES (100,10,1,'first',NULL,103,NULL)"
    )
    connection.execute(
        "INSERT INTO messages (id,group_id,user_id,body,file_id,created_at,reply_to_id) "
        "VALUES (101,10,2,'reply','f1',104,100)"
    )
    connection.executemany(
        "INSERT INTO conversation_user_state (user_id,group_id,last_read_message_id,updated_at) VALUES (?,?,?,?)",
        [(1, 10, 100, 105), (2, 10, 100, 105)],
    )
    connection.execute(
        "INSERT INTO group_member_events (id,group_id,user_id,username_snapshot,event_type,created_at,actor_user_id,actor_username_snapshot) "
        "VALUES (200,10,NULL,'former-user','member_left',106,1,'alice')"
    )
    connection.execute("INSERT INTO blocked_users (blocker_id,blocked_id,created_at) VALUES (1,2,107)")
    connection.execute("INSERT INTO message_reactions (message_id,user_id,emoji,created_at) VALUES (100,2,'👍',108)")
    connection.execute("INSERT INTO message_stars (message_id,user_id,created_at) VALUES (100,1,109)")
    connection.execute("INSERT INTO message_reports (message_id,user_id,created_at) VALUES (100,2,110)")
    connection.execute("INSERT INTO message_user_deletions (message_id,user_id,deleted_at) VALUES (100,2,111)")
    connection.execute("INSERT INTO message_user_hidden (message_id,user_id,hidden_at) VALUES (101,1,112)")
    connection.commit()
    connection.close()
    return path


def _open_rw(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA foreign_keys=OFF")
    return connection


def test_valid_source_inventory_and_dependencies(source_db: Path) -> None:
    result = _inspect_source(source_db)
    assert result["status"] == "passed"
    assert result["schema"]["status"] == "passed"
    assert result["integrity"]["status"] == "passed"
    assert result["foreign_keys"]["violations"] == 0
    assert result["inventory"]["counts"]["groups"] == 1
    assert result["inventory"]["counts"]["messages"] == 2
    assert result["inventory"]["counts"]["files_dependency"] == 1
    assert result["validations"]["direct_messages"]["direct_message_groups"] == 1
    assert result["validations"]["message_references"]["unresolved_replies"] == 0


def test_sqlite_source_is_opened_read_only(source_db: Path) -> None:
    connection = open_source_readonly(source_db)
    try:
        assert connection.execute("PRAGMA query_only").fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            connection.execute("DELETE FROM messages")
    finally:
        connection.rollback()
        connection.close()
    assert _inspect_source(source_db)["inventory"]["counts"]["messages"] == 2


def test_noncanonical_dm_identity_blocks_preflight(source_db: Path) -> None:
    connection = _open_rw(source_db)
    connection.execute("UPDATE groups SET name='dm:2:1' WHERE id=10")
    connection.commit()
    connection.close()
    result = _inspect_source(source_db)
    assert result["status"] == "blocked"
    assert any(issue["code"] == "direct_message_identity_anomalies" for issue in result["issues"])


def test_dm_with_wrong_member_pair_blocks_preflight(source_db: Path) -> None:
    connection = _open_rw(source_db)
    connection.execute("DELETE FROM members WHERE group_id=10 AND user_id=2")
    connection.commit()
    connection.close()
    result = _inspect_source(source_db)
    assert result["status"] == "blocked"
    assert result["validations"]["direct_messages"]["invalid_participant_pairs"] == 1


def test_unresolved_reply_blocks_preflight(source_db: Path) -> None:
    connection = _open_rw(source_db)
    connection.execute("UPDATE messages SET reply_to_id=999 WHERE id=101")
    connection.commit()
    connection.close()
    result = _inspect_source(source_db)
    assert result["status"] == "blocked"
    assert result["validations"]["message_references"]["unresolved_replies"] == 1


def test_unresolved_forward_is_reported_but_preserved(source_db: Path) -> None:
    connection = _open_rw(source_db)
    connection.execute("UPDATE messages SET forwarded_from_id=999 WHERE id=101")
    connection.commit()
    connection.close()
    result = _inspect_source(source_db)
    assert result["status"] == "passed_with_warnings"
    assert result["validations"]["message_references"]["unresolved_forwards"] == 1
    assert any(issue["code"] == "unresolved_forward_references_preserved_verbatim" for issue in result["issues"])


def test_unresolved_last_read_cursor_is_reported_but_not_reset(source_db: Path) -> None:
    connection = _open_rw(source_db)
    connection.execute("UPDATE conversation_user_state SET last_read_message_id=999 WHERE user_id=1")
    connection.commit()
    connection.close()
    result = _inspect_source(source_db)
    assert result["status"] == "passed_with_warnings"
    assert result["validations"]["message_references"]["unresolved_conversation_read_cursors"] == 1


def test_missing_message_file_metadata_blocks_preflight(source_db: Path) -> None:
    connection = _open_rw(source_db)
    connection.execute("DELETE FROM files WHERE id='f1'")
    connection.commit()
    connection.close()
    result = _inspect_source(source_db)
    assert result["status"] == "blocked"
    assert result["validations"]["message_references"]["missing_referenced_file_rows"] == 1


def test_missing_source_column_is_blocked(source_db: Path) -> None:
    connection = _open_rw(source_db)
    connection.execute("ALTER TABLE messages RENAME COLUMN forwarded_from_id TO forwarded_legacy")
    connection.commit()
    connection.close()
    result = _inspect_source(source_db)
    assert result["status"] == "blocked"
    assert "messages" in result["schema"]["missing_columns"]
    assert "forwarded_from_id" in result["schema"]["missing_columns"]["messages"]


def test_digest_is_content_independent_in_report(source_db: Path) -> None:
    result = _inspect_source(source_db)
    rendered = str(result)
    assert "first" not in rendered
    assert "reply" not in rendered
    assert "argon2id$test" not in rendered
    assert len(result["inventory"]["integrity_digests"]["messages"]["sha256"]) == 64


def test_message_expiry_does_not_exclude_rows(source_db: Path) -> None:
    connection = _open_rw(source_db)
    connection.execute("UPDATE messages SET expires_at=1 WHERE id=100")
    connection.commit()
    connection.close()
    result = _inspect_source(source_db)
    assert result["status"] == "passed"
    assert result["inventory"]["counts"]["messages"] == 2
    assert result["inventory"]["counts"]["messages_expired"] == 1
