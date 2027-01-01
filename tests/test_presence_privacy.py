"""Presence batching must preserve the existing per-user privacy decisions."""
from contextlib import contextmanager
import sqlite3

from app import privacy


def test_presence_matches_privacy_rules_without_writing(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE users(id INTEGER PRIMARY KEY);
        CREATE TABLE user_settings(user_id INTEGER PRIMARY KEY, show_activity INTEGER DEFAULT 1,
                                   activity_visibility TEXT DEFAULT 'everyone');
        CREATE TABLE blocked_users(blocker_id INTEGER, blocked_id INTEGER);
        CREATE TABLE groups(id INTEGER PRIMARY KEY, kind TEXT);
        CREATE TABLE members(group_id INTEGER, user_id INTEGER);
        CREATE TABLE privacy_exceptions(user_id INTEGER, setting TEXT, excluded_user_id INTEGER);
        INSERT INTO users VALUES(1),(2),(3),(4),(5),(6),(7),(8),(9),(10);
        INSERT INTO user_settings VALUES
          (1,1,'nobody'),(2,1,'everyone'),(3,1,'contacts'),(4,1,'contacts'),
          (5,1,'except'),(6,1,'except'),(7,0,'everyone'),(8,1,'nobody'),
          (9,1,'everyone');
        INSERT INTO groups VALUES(1,'dm'),(2,'dm'),(3,'dm');
        INSERT INTO members VALUES(1,1),(1,3),(2,1),(2,5),(3,1),(3,6);
        INSERT INTO privacy_exceptions VALUES(6,'activity_visibility',1);
        INSERT INTO blocked_users VALUES(2,1),(1,9);
    """)

    @contextmanager
    def db():
        yield conn

    monkeypatch.setattr(privacy.core, "db", db)
    try:
        before = conn.total_changes
        targets = list(range(1, 12))
        assert privacy.visible_online_ids(1, targets) == [1, 3, 5, 10]
        assert privacy.visible_online_ids(99, targets) == []
        assert conn.total_changes == before
        # Compare with the original single-owner permission checks for real users.
        expected = []
        for target in targets[:-1]:
            settings = privacy.ensure_user_settings(conn, target)
            if settings["show_activity"] and privacy.can_view_user_field(
                conn, target, 1, "activity_visibility"
            ):
                expected.append(target)
        assert privacy.visible_online_ids(1, targets) == expected
        conn.execute("UPDATE user_settings SET show_activity=0 WHERE user_id=1")
        assert privacy.visible_online_ids(1, targets) == []
    finally:
        conn.close()
