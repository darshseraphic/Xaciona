"""Provision only the private Compose database. Never rotate existing credentials."""
import hashlib
import hmac
import os
from pathlib import Path
import secrets
import sys
import time

import psycopg
from psycopg import sql
from cryptography.fernet import Fernet
from deployment.native_stages import stage

DATA = Path(os.environ.get("XACIONA_POSTGRES_DATA") or os.environ.get("XACIONACHAT_DATA", "/app/data")).expanduser().resolve()
STATE = Path(os.environ.get("XACIONA_PROVISION_STATE", "/run"))
ORDINARY_TABLES = (
    "groups", "members", "user_settings", "messages", "message_reactions",
    "message_stars", "message_user_hidden", "message_user_deletions",
    "conversation_user_state", "files", "uploads", "polls", "poll_options",
    "poll_votes", "blocked_users", "group_member_events", "rate_limit_buckets",
    "privacy_exceptions", "message_reports", "file_upload_approval_requests", "join_requests",
)


def secret(name):
    return (STATE / name / "password").read_text(encoding="utf-8")


def main(credentials=None):
    def get_secret(name):
        return credentials[name] if credentials is not None else secret(name)
    if any((DATA / name).exists() for name in ("officechat.db", "officechat.db-wal", "officechat.db-shm")):
        raise RuntimeError("PostgreSQL storage must be separate from legacy SQLite storage")
    # This entry point is intentionally limited to the Compose-owned endpoint.
    host = os.environ.get("XACIONA_DB_HOST")
    external = os.environ.get("XACIONA_PROVISION_EXTERNAL") == "approved"
    if (not host or (host != "db" and not external) or
            os.environ.get("XACIONA_DB_NAME") != "xaciona" or
            os.environ.get("XACIONA_DB_BACKEND") != "postgresql" or
            os.environ.get("XACIONA_DB_SSL_MODE") != "verify-full"):
        raise RuntimeError("Unexpected provisioning target")
    opts = dict(host=host, port=int(os.environ.get("XACIONA_DB_PORT", "5432")),
                dbname="xaciona", sslmode="verify-full",
                sslrootcert=os.environ["XACIONA_DB_SSL_ROOT_CERT"],
                gssencmode="disable", connect_timeout=10)
    with stage("Database roles and permissions"):
        with psycopg.connect(user="postgres", password=get_secret("admin"), **opts) as conn:
            # Avoid including a password-bearing role statement in server error logs.
            conn.execute("SET log_min_error_statement = panic")
            conn.execute("SET log_statement = 'none'")
            if conn.execute("SELECT current_database(), session_user").fetchone() != ("xaciona", "postgres"):
                raise RuntimeError("Unexpected database identity")
            roles = dict(conn.execute(
                "SELECT rolname, rolcanlogin AND NOT (rolsuper OR rolcreatedb OR rolcreaterole "
                "OR rolreplication OR rolbypassrls) AND NOT rolinherit FROM pg_roles "
                "WHERE rolname IN ('xaciona_owner','xaciona_migrator','xaciona_app')").fetchall())
            if not roles:
                conn.execute("CREATE ROLE xaciona_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE")
                for role, password in (("xaciona_migrator", get_secret("migrator")), ("xaciona_app", get_secret("app"))):
                    conn.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT NOSUPERUSER NOCREATEDB "
                                         "NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD {}")
                                 .format(sql.Identifier(role), sql.Literal(password)))
                conn.execute("GRANT xaciona_owner TO xaciona_migrator WITH ADMIN FALSE, INHERIT FALSE, SET TRUE")
                conn.execute("ALTER DATABASE xaciona OWNER TO xaciona_owner")
                conn.execute("REVOKE CONNECT, TEMPORARY ON DATABASE xaciona FROM PUBLIC")
                conn.execute("GRANT CONNECT ON DATABASE xaciona TO xaciona_app, xaciona_migrator")
                conn.execute("CREATE SCHEMA xaciona AUTHORIZATION xaciona_owner")
                conn.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
                conn.execute("REVOKE ALL ON SCHEMA xaciona FROM PUBLIC")
                conn.execute("GRANT USAGE ON SCHEMA xaciona TO xaciona_app")
            elif roles != {"xaciona_owner": False, "xaciona_migrator": True, "xaciona_app": True}:
                raise RuntimeError("Unexpected existing role state")
            unsafe = conn.execute("SELECT count(*) FROM pg_roles WHERE rolname IN "
                "('xaciona_owner','xaciona_migrator','xaciona_app') AND "
                "(rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)").fetchone()[0]
            memberships = conn.execute("SELECT count(*) FROM pg_auth_members m "
                "JOIN pg_roles r ON r.oid=m.member WHERE r.rolname='xaciona_app'").fetchone()[0]
            owner = conn.execute("SELECT pg_get_userbyid(datdba) FROM pg_database "
                                 "WHERE datname=current_database()").fetchone()[0]
            schema_owner = conn.execute("SELECT pg_get_userbyid(nspowner) FROM pg_namespace "
                                        "WHERE nspname='xaciona'").fetchone()
            if (unsafe or memberships or owner != "xaciona_owner" or
                    schema_owner != ("xaciona_owner",) or
                    not conn.execute("SELECT pg_has_role('xaciona_migrator','xaciona_owner','SET')").fetchone()[0]):
                raise RuntimeError("Unsafe database ownership or role membership")

    with stage("Initial schema and security storage"):
        with psycopg.connect(user="xaciona_migrator", password=get_secret("migrator"),
                             autocommit=True, **opts) as conn:
            if conn.execute("SELECT current_database(), session_user").fetchone() != ("xaciona", "xaciona_migrator"):
                raise RuntimeError("Unexpected migration identity")
            count = conn.execute("SELECT count(*) FROM pg_tables WHERE schemaname='xaciona'").fetchone()[0]
            fresh = count == 0
            if not count:
                paths = [DATA / n for n in ("audit.key", "rate_limit.key", "totp.key")]
                if any(DATA.iterdir()):
                    raise RuntimeError("Nonempty storage without schema; restore matching state")
                for path, value in zip(paths, (secrets.token_bytes(32), secrets.token_bytes(32), Fernet.generate_key())):
                    with path.open("xb") as stream:
                        os.chmod(path, 0o600)
                        stream.write(value)
                from app.database.backends.postgresql_schema import SCHEMA_SQL
                conn.execute(SCHEMA_SQL, prepare=False)
                conn.execute("RESET ROLE")
                with conn.transaction():
                    conn.execute("SET LOCAL ROLE xaciona_owner")
                    for table in ORDINARY_TABLES:
                        privileges = "SELECT, INSERT, UPDATE" if table in {"join_requests", "user_settings"} else "SELECT, INSERT, UPDATE, DELETE"
                        conn.execute(sql.SQL("GRANT {} ON xaciona.{} TO xaciona_app")
                                     .format(sql.SQL(privileges), sql.Identifier(table)))
                    for table in ORDINARY_TABLES:
                        seqs = conn.execute("SELECT pg_get_serial_sequence(%s, a.attname) "
                            "FROM pg_attribute a WHERE a.attrelid=%s::regclass AND a.attnum>0 "
                            "AND NOT a.attisdropped", ("xaciona." + table, "xaciona." + table)).fetchall()
                        for (seq,) in seqs:
                            if seq:
                                schema, name = seq.split(".")
                                conn.execute(sql.SQL("GRANT USAGE ON SEQUENCE {} TO xaciona_app")
                                             .format(sql.Identifier(schema, name)))
            for name in ("audit.key", "rate_limit.key", "totp.key"):
                if not (DATA / name).is_file():
                    raise RuntimeError("Missing matching security material")

    # Reuse the versioned migration runner and application database adapter.
    os.environ["XACIONA_DB_USER"] = "xaciona_migrator"
    if credentials is None:
        os.environ["XACIONA_DB_PASSWORD_FILE"] = str(STATE / "migrator" / "password")
    else:
        os.environ.pop("XACIONA_DB_PASSWORD_FILE", None)
        os.environ["XACIONA_DB_PASSWORD"] = get_secret("migrator")
    from app.database.config import load_database_settings
    from app.database.backends.postgresql import PostgreSQLBackend
    from app.database.backends.postgresql_migrations import initialize_postgresql_schema_and_migrations
    backend = PostgreSQLBackend(load_database_settings())
    try:
        with backend.transaction() as conn:
            with stage("Versioned PostgreSQL migrations"):
                status = initialize_postgresql_schema_and_migrations(conn, backend)
            if not status.is_up_to_date:
                raise RuntimeError("Migration incomplete")
            conn.execute("SET LOCAL ROLE xaciona_owner")
            marker = conn.execute("SELECT value FROM security_state WHERE key='audit_key_check'").fetchone()
            if not marker:
                if not fresh:
                    raise RuntimeError("Existing database has no security marker; restore matching state")
                if conn.execute("SELECT count(*) AS n FROM security_audit_events").fetchone()["n"]:
                    raise RuntimeError("Unexpected existing audit history")
                from app import audit
                audit_key = (DATA / "audit.key").read_bytes()
                rate_key = (DATA / "rate_limit.key").read_bytes()
                stamp = int(time.time())
                conn.execute("INSERT INTO security_state(key,value,updated_at) VALUES ('audit_key_check',?,?)",
                    (hmac.new(audit_key, b"xaciona-audit-key-integrity-v1", hashlib.sha256).hexdigest(), stamp))
                conn.execute("INSERT INTO server_settings(key,value,updated_at) VALUES ('rate_limit_key_check',?,?)",
                    (hmac.new(rate_key, b"xaciona-rate-limit-key-integrity-v1", hashlib.sha256).hexdigest(), stamp))
                digest = audit._legacy_digest(conn, audit_key, 0)
                head = hmac.new(audit_key, b"xaciona-audit-baseline-v1" + bytes(1) +
                    audit._canonical({"last_event_id": 0, "legacy_digest": digest}), hashlib.sha256).hexdigest()
                cp = conn.execute("INSERT INTO security_audit_checkpoints(created_at,kind,last_event_id,"
                    "chain_head,legacy_digest,previous_checkpoint_hash,checkpoint_hash) "
                    "VALUES (?, ?, 0, ?, ?, NULL, '') RETURNING id",
                    (stamp, "layer6_migration_baseline", head, digest)).fetchone()["id"]
                payload = audit._checkpoint_payload(checkpoint_id=cp, created_at=stamp,
                    kind="layer6_migration_baseline", last_event_id=0, chain_head=head,
                    legacy_digest=digest, previous_checkpoint_hash=None)
                mac = hmac.new(audit_key, b"xaciona-audit-checkpoint-v1" + bytes(1) + audit._canonical(payload),
                               hashlib.sha256).hexdigest()
                conn.execute("UPDATE security_audit_checkpoints SET checkpoint_hash=? WHERE id=?", (mac, cp))
                conn.execute("INSERT INTO security_audit_chain_state(id,last_event_id,chain_head,state_mac,updated_at) "
                    "VALUES (1,0,?,?,?)", (head, audit._state_mac(audit_key, 0, head), stamp))
            else:
                audit_key = (DATA / "audit.key").read_bytes()
                rate_key = (DATA / "rate_limit.key").read_bytes()
                rate_marker = conn.execute("SELECT value FROM server_settings WHERE key='rate_limit_key_check'").fetchone()
                expected_audit = hmac.new(audit_key, b"xaciona-audit-key-integrity-v1", hashlib.sha256).hexdigest()
                expected_rate = hmac.new(rate_key, b"xaciona-rate-limit-key-integrity-v1", hashlib.sha256).hexdigest()
                if (not hmac.compare_digest(marker["value"], expected_audit) or not rate_marker or
                        not hmac.compare_digest(rate_marker["value"], expected_rate)):
                    raise RuntimeError("Database and security material do not match")
            # Older provisioning granted DELETE on these tables. Account cleanup
            # must go through the PG-9 scoped functions, including on resume.
            conn.execute("REVOKE DELETE ON xaciona.join_requests, xaciona.user_settings FROM xaciona_app")
    finally:
        backend.close()
    print("PostgreSQL provisioning and migrations completed.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        state = getattr(exc, "sqlstate", None)
        detail = f", SQLSTATE {state}" if state and len(state) == 5 and state.isalnum() else ""
        if isinstance(exc, FileNotFoundError) and exc.filename:
            for role in ("admin", "migrator", "app"):
                if Path(exc.filename) == STATE / role / "password":
                    detail += f", missing {role} secret mount"
                    break
        print(f"Provisioning failed ({type(exc).__name__}{detail}); preserve volumes and inspect the recovery procedure.", file=sys.stderr)
        sys.exit(1)
