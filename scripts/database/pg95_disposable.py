"""Provision a private PG-18 cluster for PG-9.5. No existing target is accepted."""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]


def clean_environment() -> dict[str, str]:
    allowed = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP",
               "HOME", "USERPROFILE", "LANG", "LC_ALL", "LD_LIBRARY_PATH"}
    return {k: v for k, v in os.environ.items() if k.upper() in allowed}


def command(args: list[str], env: dict[str, str]) -> None:
    result = subprocess.run(args, env=env, cwd=ROOT, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=120, check=False)
    if result.returncode:
        raise RuntimeError(f"{Path(args[0]).stem} failed (exit {result.returncode})")


def private_test_directory(path: Path) -> None:
    """Create a new synthetic fixture directory with the required protection."""
    path.mkdir(mode=0o700, exist_ok=False)
    if os.name == "nt":
        script = r"""
$ErrorActionPreference = 'Stop'
$path = $env:XACIONA_NEW_TEST_DIRECTORY
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
& icacls.exe $path /inheritance:r /grant:r "*$($sid.Value):(OI)(CI)F" '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' | Out-Null
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
"""
        env = clean_environment()
        env["XACIONA_NEW_TEST_DIRECTORY"] = str(path.absolute())
        command(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], env)


@contextlib.contextmanager
def private_cluster(pg_bin: Path, openssl: Path, workers: int, *, wal_archive=False, retain_root=False):
    import psycopg
    from psycopg import sql

    env = clean_environment()
    suffix = ".exe" if os.name == "nt" else ""
    initdb, ctl = (str(pg_bin / (n + suffix)) for n in ("initdb", "pg_ctl"))
    version = subprocess.run([initdb, "--version"], env=env, capture_output=True, text=True, check=True)
    if " 18." not in version.stdout:
        raise RuntimeError("PG-9.5 requires PostgreSQL 18 binaries")
    root = ROOT / "artifacts" / ("pg95-private-" + secrets.token_hex(12))
    root.parent.mkdir(parents=True, exist_ok=True)
    private_test_directory(root)
    cluster, data = root / "cluster", root / "app-data"
    data.mkdir(mode=0o700)
    (data / "files").mkdir()
    (data / "uploads_tmp").mkdir()
    admin_pw, migration_pw, app_pw = (secrets.token_urlsafe(32) for _ in range(3))
    dbname = "xaciona_pg95_load_" + secrets.token_hex(6) + "_test"
    cert, key, pwfile = root / "server.crt", root / "server.key", root / "password"
    started = False
    try:
        pwfile.write_text(admin_pw + "\n", encoding="utf-8")
        try:
            command([initdb, "-D", str(cluster), "-U", "rehearsal_admin",
                     "--auth-host=scram-sha-256", "--auth-local=scram-sha-256",
                     "--pwfile", str(pwfile)], env)
        finally:
            pwfile.unlink(missing_ok=True)
        command([str(openssl), "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                 "-keyout", str(key), "-out", str(cert), "-subj", "/CN=127.0.0.1",
                 "-addext", "subjectAltName=IP:127.0.0.1"], env)
        shutil.copyfile(cert, cluster / "server.crt")
        shutil.copyfile(key, cluster / "server.key")
        if os.name != "nt":
            # PostgreSQL rejects server private keys readable by group or others.
            (cluster / "server.key").chmod(0o600)
        with (cluster / "postgresql.conf").open("a", encoding="utf-8") as f:
            f.write("\nssl=on\nlisten_addresses='127.0.0.1'\n")
            if os.name != "nt":
                # Disposable tests use TLS over loopback, without a system socket directory.
                f.write("unix_socket_directories=''\n")
            if wal_archive:
                from tools.database_backup.wal import archive_command
                archive = root / "wal-archive"
                private_test_directory(archive)
                cmd = archive_command(archive).replace("\\", "\\\\").replace("'", "''")
                f.write(f"wal_level=replica\narchive_mode=on\narchive_command='{cmd}'\n")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        command([ctl, "-D", str(cluster), "-l", str(root / "postgres.log"), "-w", "start",
                 "-o", f"-p {port}"], env)
        started = True
        opts = dict(host="127.0.0.1", port=port, user="rehearsal_admin", password=admin_pw,
                    sslmode="verify-full", sslrootcert=str(cert), gssencmode="disable",
                    connect_timeout=5, autocommit=True)
        with psycopg.connect(dbname="postgres", **opts) as conn:
            actual = conn.execute("SHOW data_directory").fetchone()[0]
            if Path(actual).resolve() != cluster.resolve():
                raise RuntimeError("Unexpected PostgreSQL cluster identity")
            conn.execute("CREATE ROLE xaciona_owner NOLOGIN")
            for role, password in (("xaciona_migrator", migration_pw), ("xaciona_app", app_pw)):
                conn.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE "
                                     "NOREPLICATION NOBYPASSRLS PASSWORD {}").format(
                                         sql.Identifier(role), sql.Literal(password)))
            conn.execute("GRANT xaciona_owner TO xaciona_migrator WITH ADMIN FALSE, INHERIT FALSE, SET TRUE")
            conn.execute(sql.SQL("CREATE DATABASE {} OWNER xaciona_owner").format(sql.Identifier(dbname)))
        with psycopg.connect(dbname=dbname, **opts) as conn:
            if conn.execute("SELECT current_database()").fetchone()[0] != dbname:
                raise RuntimeError("Unexpected database identity")
            conn.execute("CREATE SCHEMA xaciona AUTHORIZATION xaciona_owner")
            conn.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
            conn.execute("GRANT USAGE ON SCHEMA xaciona TO xaciona_app")
        child = dict(env, XACIONA_DB_BACKEND="postgresql", XACIONA_DB_HOST="127.0.0.1",
                     XACIONA_DB_PORT=str(port), XACIONA_DB_NAME=dbname, XACIONA_DB_USER="xaciona_migrator",
                     XACIONA_DB_PASSWORD=migration_pw, XACIONA_DB_SSL_MODE="verify-full",
                     XACIONA_DB_SSL_ROOT_CERT=str(cert), XACIONA_DATA=str(data),
                     XACIONA_DB_POOL_MIN="1", XACIONA_DB_POOL_MAX="4", XACIONA_DB_POOL_TIMEOUT="1",
                     XACIONA_DISABLE_BACKGROUND_MAINTENANCE="true", XACIONA_PG95_WORKERS=str(workers))
        # The application bootstrap runs in a child with only this environment.
        child["XACIONA_PG95_PASSWORD"] = secrets.token_urlsafe(24)
        command([sys.executable, "-m", "scripts.database.pg95_seed"], child)
        child.update(XACIONA_DB_USER="xaciona_app", XACIONA_DB_PASSWORD=app_pw)
        yield child, dict(database=dbname, port=port, cluster=cluster, root=root, admin=opts,
                          migrator_password=migration_pw)
    finally:
        if started:
            command([ctl, "-D", str(cluster), "-m", "fast", "-w", "stop"], env)
        # Only the directory created by this invocation is eligible for cleanup.
        if not retain_root and root.parent.resolve() == (ROOT / "artifacts").resolve() and root.name.startswith("pg95-private-"):
            shutil.rmtree(root)
