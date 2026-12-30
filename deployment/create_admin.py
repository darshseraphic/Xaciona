"""Explicit, interactive first-administrator provisioning in the migration container."""
import getpass
import os
import re
import sys
import time


def main():
    if not sys.stdin.isatty():
        raise RuntimeError("Interactive terminal required")
    from app.database.config import load_database_settings
    from app.database.backends.postgresql import PostgreSQLBackend
    from app.security import hash_password
    os.environ["XACIONA_DB_USER"] = "xaciona_migrator"
    if not os.environ.get("XACIONA_DB_PASSWORD"):
        os.environ["XACIONA_DB_PASSWORD_FILE"] = "/run/migrator/password"
    settings = load_database_settings()
    if ((settings.backend, settings.postgres_database, settings.postgres_user,
            settings.postgres_ssl_mode) != ("postgresql", "xaciona", "xaciona_migrator", "verify-full")
            or not settings.postgres_host
            or (settings.postgres_host != "db" and os.environ.get("XACIONA_PROVISION_EXTERNAL") != "approved")):
        raise RuntimeError("Unexpected target")
    username = input("Initial administrator username: ").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username):
        raise RuntimeError("Invalid username")
    password = getpass.getpass("Password: ")
    from app.config import MIN_PASSWORD_CHARS
    if len(password) < MIN_PASSWORD_CHARS or password != getpass.getpass("Confirm password: "):
        raise RuntimeError("Invalid password")
    create_first_admin(settings, username, password)
    print("Initial administrator created.")


def create_first_admin(settings, username, password):
    """Create the first administrator with validated, caller-supplied credentials."""
    from app.database.backends.postgresql import PostgreSQLBackend
    from app.security import hash_password
    from app.config import MIN_PASSWORD_CHARS
    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username) or len(password) < MIN_PASSWORD_CHARS:
        raise RuntimeError("Invalid administrator credentials")
    backend = PostgreSQLBackend(settings)
    try:
        with backend.transaction() as conn:
            conn.execute("SET LOCAL ROLE xaciona_owner")
            conn.execute("SELECT pg_advisory_xact_lock(71829401)")
            if conn.execute("SELECT count(*) AS n FROM users").fetchone()["n"]:
                raise RuntimeError("Database already has users")
            stamp = int(time.time())
            uid = conn.execute("INSERT INTO users(username,display_name,password_hash,is_admin,created_at) "
                "VALUES (?,?,?,1,?) RETURNING id", (username, username, hash_password(password), stamp)
            ).fetchone()["id"]
            gid = conn.execute("INSERT INTO groups(name,kind,created_by,created_at) "
                "VALUES ('General','chat',?,?) RETURNING id", (uid, stamp)).fetchone()["id"]
            conn.execute("INSERT INTO members(group_id,user_id,role) VALUES (?,?,'admin')", (gid, uid))
            conn.execute("INSERT INTO user_settings(user_id) VALUES (?)", (uid,))
            conn.execute("INSERT INTO security_state(key,value,updated_at) VALUES ('bootstrap_completed','1',?) "
                         "ON CONFLICT (key) DO UPDATE SET value='1', updated_at=excluded.updated_at", (stamp,))
    finally:
        backend.close()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("Administrator provisioning refused or failed.", file=sys.stderr)
        sys.exit(1)
