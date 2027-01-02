"""Bootstrap only the freshly provisioned PG-9.5 cluster (child process)."""
from __future__ import annotations

import hashlib
import hmac
import os
from pathlib import Path
import secrets
import time


def main() -> None:
    import psycopg
    from psycopg import sql
    from app.database.config import load_database_settings
    from app.database.backends.postgresql import PostgreSQLBackend
    from app.database.backends.postgresql_schema import SCHEMA_SQL
    from app.database.backends.postgresql_migrations import initialize_postgresql_schema_and_migrations

    settings = load_database_settings()
    if (settings.backend != "postgresql" or settings.postgres_host != "127.0.0.1"
            or settings.postgres_user != "xaciona_migrator" or settings.postgres_ssl_mode != "verify-full"
            or not settings.postgres_database.startswith("xaciona_pg95_load_")
            or not settings.postgres_database.endswith("_test")):
        raise RuntimeError("Refusing non-PG-9.5 target")
    workers = int(os.environ["XACIONA_PG95_WORKERS"])
    if not 1 <= workers <= 32:
        raise ValueError("Invalid worker count")
    options = dict(host=settings.postgres_host, port=settings.postgres_port,
                   dbname=settings.postgres_database, user=settings.postgres_user,
                   password=settings.postgres_password, sslmode="verify-full",
                   sslrootcert=settings.postgres_ssl_root_cert, gssencmode="disable", autocommit=True)
    with psycopg.connect(**options) as conn:
        if conn.execute("SELECT current_database(),session_user").fetchone() != (
                settings.postgres_database, "xaciona_migrator"):
            raise RuntimeError("Unexpected seed identity")
        conn.execute(SCHEMA_SQL, prepare=False)
        conn.execute("RESET ROLE")
        conn.execute("SET ROLE xaciona_owner")
        # Grant only workload tables. Security migrations install their own grants.
        for table in ("groups", "members", "user_settings", "sessions", "login_challenges",
                      "messages", "message_reactions", "message_stars", "message_user_hidden",
                      "message_user_deletions", "conversation_user_state", "files", "uploads",
                      "polls", "poll_options", "poll_votes", "blocked_users", "privacy_exceptions", "group_member_events",
                      "rate_limit_buckets"):
            conn.execute(sql.SQL("GRANT SELECT,INSERT,UPDATE,DELETE ON xaciona.{} TO xaciona_app")
                         .format(sql.Identifier(table)))
        for table in ("groups", "messages", "polls", "poll_options", "group_member_events"):
            row = conn.execute("SELECT pg_get_serial_sequence(%s,'id')", ("xaciona." + table,)).fetchone()
            if row[0]:
                schema, name = row[0].split(".")
                conn.execute(sql.SQL("GRANT USAGE ON SEQUENCE {} TO xaciona_app").format(
                    sql.Identifier(schema, name)))
        conn.execute("RESET ROLE")

    backend = PostgreSQLBackend(settings)
    try:
        with backend.transaction() as conn:
            initialize_postgresql_schema_and_migrations(conn, backend)
        from app import audit
        from app.security import hash_password
        from cryptography.fernet import Fernet
        data = Path(settings.data_dir)
        audit_key, rate_key = secrets.token_bytes(32), secrets.token_bytes(32)
        for name, value in (("audit.key", audit_key), ("rate_limit.key", rate_key),
                            ("totp.key", Fernet.generate_key())):
            with (data / name).open("xb") as f:
                f.write(value)
        stamp = int(time.time())
        password_hash = hash_password(os.environ["XACIONA_PG95_PASSWORD"])
        with backend.transaction() as conn:
            conn.execute("SET LOCAL ROLE xaciona_owner")
            conn.execute("INSERT INTO security_state(key,value,updated_at) VALUES ('audit_key_check',?,?)",
                         (hmac.new(audit_key, b"xaciona-audit-key-integrity-v1", hashlib.sha256).hexdigest(), stamp))
            conn.execute("INSERT INTO server_settings(key,value,updated_at) VALUES ('rate_limit_key_check',?,?)",
                         (hmac.new(rate_key, b"xaciona-rate-limit-key-integrity-v1", hashlib.sha256).hexdigest(), stamp))
            # The existing audit helpers define the signed empty baseline format.
            digest = audit._legacy_digest(conn, audit_key, 0)
            head = hmac.new(audit_key, b"xaciona-audit-baseline-v1\0" + audit._canonical(
                {"last_event_id": 0, "legacy_digest": digest}), hashlib.sha256).hexdigest()
            checkpoint = conn.execute(
                "INSERT INTO security_audit_checkpoints(created_at,kind,last_event_id,chain_head,legacy_digest,"
                "previous_checkpoint_hash,checkpoint_hash) VALUES (?, ?, 0, ?, ?, NULL, '') RETURNING id",
                (stamp, "layer6_migration_baseline", head, digest)).fetchone()["id"]
            payload = audit._checkpoint_payload(checkpoint_id=checkpoint, created_at=stamp,
                kind="layer6_migration_baseline", last_event_id=0, chain_head=head,
                legacy_digest=digest, previous_checkpoint_hash=None)
            mac = hmac.new(audit_key, b"xaciona-audit-checkpoint-v1\0" + audit._canonical(payload),
                           hashlib.sha256).hexdigest()
            conn.execute("UPDATE security_audit_checkpoints SET checkpoint_hash=? WHERE id=?", (mac, checkpoint))
            conn.execute("INSERT INTO security_audit_chain_state(id,last_event_id,chain_head,state_mac,updated_at) "
                         "VALUES (1,0,?,?,?)", (head, audit._state_mac(audit_key, 0, head), stamp))
            ids = []
            for i in range(workers):
                username = f"pg95_user_{i}"
                uid = conn.execute("INSERT INTO users(username,display_name,password_hash,created_at) "
                    "VALUES (?,?,?,?) RETURNING id", (username, username, password_hash, stamp)).fetchone()["id"]
                conn.execute("INSERT INTO user_settings(user_id) VALUES (?)", (uid,))
                ids.append(uid)
            gid = conn.execute("INSERT INTO groups(name,kind,created_by,created_at) VALUES "
                               "('PG95 workload','chat',?,?) RETURNING id", (ids[0], stamp)).fetchone()["id"]
            for uid in ids:
                conn.execute("INSERT INTO members(group_id,user_id,role) VALUES (?,?,'member')", (gid, uid))
    finally:
        backend.close()


if __name__ == "__main__":
    main()
