"""Fail-closed PostgreSQL ASGI entry point. No provisioning or key generation."""
import os
import ipaddress
from pathlib import Path
import sys


def validate():
    if os.environ.get("XACIONA_DB_BACKEND") != "postgresql":
        raise RuntimeError("Explicit PostgreSQL configuration required")
    if os.environ.get("XACIONA_DB_USER") != "xaciona_app":
        raise RuntimeError("Runtime must use xaciona_app")
    if os.environ.get("XACIONA_DB_SSL_MODE") != "verify-full":
        raise RuntimeError("Verified TLS required")
    if not os.environ.get("XACIONA_DB_HOST") or not os.environ.get("XACIONA_DB_NAME"):
        raise RuntimeError("Explicit database target required")
    if not os.environ.get("XACIONA_DB_SSL_ROOT_CERT"):
        raise RuntimeError("Trusted CA required")
    from app.database.config import load_database_settings
    from cryptography.fernet import Fernet
    import psycopg

    settings = load_database_settings()
    if not settings.postgres_password or not Path(settings.postgres_ssl_root_cert).is_file():
        raise RuntimeError("Credential or CA missing")
    if not (os.environ.get("XACIONA_POSTGRES_DATA") or os.environ.get("XACIONACHAT_DATA")):
        raise RuntimeError("Explicit application data directory required")
    if any((settings.data_dir / name).exists() for name in
           ("officechat.db", "officechat.db-wal", "officechat.db-shm")):
        raise RuntimeError("PostgreSQL storage must be separate from legacy SQLite storage")
    for name in ("audit.key", "rate_limit.key", "totp.key"):
        path = settings.data_dir / name
        if path.is_symlink() or not path.is_file():
            raise RuntimeError("Matching security material is required")
        value = path.read_bytes()
        if name == "totp.key":
            totp = Fernet(value)
        elif len(value) != 32:
            raise RuntimeError("Invalid security material")
    with psycopg.connect(host=settings.postgres_host, port=settings.postgres_port,
            dbname=settings.postgres_database, user="xaciona_app",
            password=settings.postgres_password, sslmode="verify-full",
            sslrootcert=settings.postgres_ssl_root_cert, gssencmode="disable",
            connect_timeout=10) as conn:
        row = conn.execute("SELECT current_database(), session_user, "
            "(SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid())").fetchone()
        if row != (settings.postgres_database, "xaciona_app", True):
            raise RuntimeError("Unexpected database identity or transport")
        privileges = conn.execute("SELECT rolsuper OR rolcreatedb OR rolcreaterole OR "
            "rolreplication OR rolbypassrls, "
            "(SELECT count(*) FROM pg_auth_members WHERE member=r.oid), "
            "(SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname=current_database()), "
            "(SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname='xaciona') "
            "FROM pg_roles r WHERE rolname=current_user").fetchone()
        if privileges != (False, 0, "xaciona_owner", "xaciona_owner"):
            raise RuntimeError("Unsafe application role or ownership")
        direct_writes = conn.execute("SELECT "
            "has_table_privilege(current_user,'xaciona.users','INSERT,DELETE'), "
            "has_column_privilege(current_user,'xaciona.users','is_admin','UPDATE'), "
            "has_column_privilege(current_user,'xaciona.users','password_hash','UPDATE'), "
            "has_column_privilege(current_user,'xaciona.users','totp_enabled','UPDATE'), "
            "has_table_privilege(current_user,'xaciona.join_requests','DELETE'), "
            "has_table_privilege(current_user,'xaciona.user_settings','DELETE')").fetchone()
        if any(direct_writes):
            raise RuntimeError("Application role has unsafe direct account privileges")
        # Verify existing encrypted factors before accepting traffic.
        with conn.cursor(name="totp_continuity") as cursor:
            cursor.execute("SELECT totp_secret_enc, totp_pending_secret_enc FROM xaciona.users "
                           "WHERE totp_secret_enc IS NOT NULL OR totp_pending_secret_enc IS NOT NULL")
            for record in cursor:
                for ciphertext in record:
                    if ciphertext is not None:
                        totp.decrypt(bytes(ciphertext))


def main():
    validate()
    import uvicorn
    from app.ws_security import WS_MAX_MESSAGE_BYTES
    proxies = os.environ.get("XACIONA_TRUSTED_PROXY_IPS", "").strip()
    if proxies:
        for address in proxies.split(","):
            ipaddress.ip_network(address.strip(), strict=False)
    uvicorn.run("app.main:app", host="0.0.0.0",
                ws="websockets", ws_max_size=WS_MAX_MESSAGE_BYTES,
                port=int(os.environ.get("XACIONA_HTTP_PORT", "8000")), proxy_headers=bool(proxies),
                forwarded_allow_ips=proxies or "127.0.0.1",
                timeout_graceful_shutdown=45)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("PostgreSQL startup refused. Check configuration, TLS, matching keys and provisioning.",
              file=sys.stderr)
        sys.exit(1)
