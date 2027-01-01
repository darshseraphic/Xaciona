"""Run a synthetic PG-10 rehearsal in a newly created private PostgreSQL cluster.

Requires local PostgreSQL 18 binaries and OpenSSL. Never connects to an existing
database or changes a service. The new cluster and evidence are retained.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import subprocess
import sys
import time
import traceback
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.database_migration.pg10_rehearsal import (  # noqa: E402
    connect_target, create_snapshot, inspect_target, inventory_custom_backup, migrate_storage_setting, open_source, prepare_snapshot, reconcile,
)


def run_command(args: list[str], *, env: dict[str, str] | None = None) -> None:
    subprocess.run(args, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), env=env)


def write_report(path: Path, data: dict) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, sort_keys=True)
        stream.write("\n")


def runtime_probe(module: str, report: Path) -> dict:
    """Start the application with its selected backend resolved at import time."""
    code = '''
import importlib, json, os, re, sys, traceback
from pathlib import Path
try:
    # PG-5/6 run before PG-7 imports the integrity marker. Only this synthetic
    # rehearsal may use the generated source key for the runtime quota probe.
    key_path = os.environ.get("XACIONA_SYNTHETIC_RATE_KEY")
    if key_path:
        from app import rate_limit
        path = Path(key_path).resolve(strict=True)
        root = Path.cwd() / "artifacts"
        if not (path.is_relative_to(root.resolve()) and path.name == "rate_limit.key"
                and any(p.startswith("pg10-wp5-") for p in path.parts)
                and os.environ.get("XACIONA_DB_HOST") == "127.0.0.1"
                and re.fullmatch(r"xaciona_pg42_rehearsal_[0-9a-f]+_test", os.environ["XACIONA_DB_NAME"])):
            raise RuntimeError("Synthetic quota probe target is not approved")
        key = path.read_bytes()
        if len(key) != 32:
            raise RuntimeError("Synthetic quota probe key is invalid")
        rate_limit._KEY = key
    m = importlib.import_module(sys.argv[1])
    if hasattr(m, "run_and_write"):
        r = m.run_and_write(Path(sys.argv[2]))
    else:
        r = m.run_pg6_runtime_acceptance(Path(sys.argv[2]))
        m._write_report(Path(sys.argv[2]), r)
except Exception as exc:
    frames = [{"file": Path(f.filename).name, "function": f.name, "line": f.lineno}
              for f in traceback.extract_tb(exc.__traceback__)]
    Path(sys.argv[2] + ".error.json").write_text(json.dumps({"error_type": type(exc).__name__, "frames": frames}), encoding="utf-8")
    sys.exit(1)
sys.exit(0 if r["status"] == "passed" else 1)
'''
    subprocess.run([sys.executable, "-c", code, module, str(report)], cwd=ROOT, check=False,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if not report.is_file():
        raise RuntimeError("Runtime probe did not produce a report")
    return json.loads(report.read_text(encoding="utf-8"))


def pg6_permission_window(host: str, port: int, db: str, password: str, cert: Path, *, restore: bool) -> None:
    """Match the historical PG-6 permission contract on this fresh cluster only."""
    tables = ("security_events", "security_audit_events", "security_audit_checkpoints",
              "security_audit_chain_state", "security_audit_alerts")
    with closing(connect_target(host, port, db, password, str(cert), writable=True)) as conn:
        identity = conn.execute("SELECT current_database() AS db, session_user AS role, "
                                "host(inet_server_addr()) AS host, inet_server_port() AS port").fetchone()
        if dict(identity) != {"db": db, "role": "xaciona_migrator", "host": host, "port": port}:
            raise RuntimeError("Unexpected permission-window target")
        conn.execute("SET LOCAL ROLE xaciona_owner")
        for table in tables:
            conn.execute(f"REVOKE ALL ON xaciona.{table} FROM xaciona_app")
            if restore:
                privileges = "SELECT,INSERT,DELETE" if table == "security_events" else "SELECT"
                conn.execute(f"GRANT {privileges} ON xaciona.{table} TO xaciona_app")
        conn.commit()


def prepare_pg7_permissions(host: str, port: int, db: str, password: str, cert: Path) -> None:
    """Prepare the PG-7 pre-hardening ACL contract on this verified private database."""
    with closing(connect_target(host, port, db, password, str(cert), writable=True)) as conn:
        identity = conn.execute("SELECT current_database() AS db, session_user AS role, "
                                "host(inet_server_addr()) AS host, inet_server_port() AS port").fetchone()
        if dict(identity) != {"db": db, "role": "xaciona_migrator", "host": host, "port": port}:
            raise RuntimeError("Unexpected permission-window target")
        conn.execute("SET LOCAL ROLE xaciona_owner")
        conn.execute("REVOKE ALL ON xaciona.security_state,xaciona.server_settings,xaciona.security_events,"
                     "xaciona.totp_recovery_codes,xaciona.security_verification_grants,"
                     "xaciona.security_audit_events,xaciona.security_audit_checkpoints,"
                     "xaciona.security_audit_chain_state,xaciona.security_audit_alerts FROM xaciona_app")
        conn.execute("GRANT SELECT (key,value) ON xaciona.server_settings TO xaciona_app")
        conn.execute("REVOKE SELECT,UPDATE ON SEQUENCE xaciona.security_events_id_seq,"
                     "xaciona.totp_recovery_codes_id_seq FROM xaciona_app")
        for table in ("security_events", "security_audit_events", "security_audit_checkpoints", "security_audit_alerts"):
            row = conn.execute("SELECT pg_get_serial_sequence(%s,'id') AS name", ("xaciona." + table,)).fetchone()
            if row["name"]:
                from psycopg import sql
                schema, name = row["name"].split(".")
                conn.execute(sql.SQL("REVOKE ALL ON SEQUENCE {} FROM xaciona_app").format(sql.Identifier(schema, name)))
        conn.commit()


def verify_security_evidence(output: Path, source: Path, target_data: Path, db: str, port: int,
                             cert: Path, password: str, admin_connection: dict, cluster: Path) -> None:
    import psycopg
    from psycopg import sql
    from dataclasses import replace
    from app.database.config import load_database_settings
    from app.database.backends.postgresql import PostgreSQLBackend
    from app.database.backends.postgresql_migrations import POSTGRESQL_MIGRATIONS, initialize_postgresql_schema_and_migrations
    from tools.database_migration.pg7_rehearsal_evidence import (
        check_identity, compare_schema, crypto_checks, foreign_key_parity, reconcile_security,
    )

    crypto = crypto_checks(source, target_data, db, port, password, cert)
    write_report(output / "crypto-continuity.json", crypto)
    if crypto["status"] != "passed":
        raise RuntimeError("Cryptographic continuity checks failed")
    with closing(open_source(source)) as src, closing(connect_target(
            "127.0.0.1", port, db, password, str(cert))) as target:
        check_identity(target, db, port)
        target.execute("SET LOCAL ROLE xaciona_owner")
        reconciliation = reconcile_security(src, target)
        write_report(output / "security-reconciliation.json", reconciliation)
        if reconciliation["status"] != "passed":
            raise RuntimeError("Strict security reconciliation failed")
        foreign_keys = foreign_key_parity(src, target)
        write_report(output / "foreign-key-parity.json", foreign_keys)
        if foreign_keys["status"] != "passed":
            raise RuntimeError("Source foreign-key parity failed")
    reference = "xaciona_pg42_rehearsal_" + secrets.token_hex(6) + "_test"
    with psycopg.connect(dbname="postgres", **admin_connection) as admin:
        actual = admin.execute("SHOW data_directory").fetchone()["data_directory"]
        if Path(actual).resolve() != cluster.resolve():
            raise RuntimeError("Unexpected reference cluster")
        admin.execute(sql.SQL("CREATE DATABASE {} OWNER xaciona_owner").format(sql.Identifier(reference)))
        admin.execute(sql.SQL("REVOKE TEMP ON DATABASE {} FROM PUBLIC").format(sql.Identifier(reference)))
    with psycopg.connect(dbname=reference, **admin_connection) as admin:
        admin.execute("CREATE SCHEMA xaciona AUTHORIZATION xaciona_owner")
        admin.execute((ROOT / "app/database/backends/postgresql_schema.sql").read_text(encoding="utf-8"), prepare=False)
        admin.execute("RESET ROLE")
    settings = replace(load_database_settings(), postgres_database=reference)
    backend = PostgreSQLBackend(settings)
    try:
        with backend.transaction() as conn:
            initialize_postgresql_schema_and_migrations(conn, backend, migrations=POSTGRESQL_MIGRATIONS[:4])
    finally:
        backend.close()
    with closing(connect_target("127.0.0.1", port, db, password, str(cert))) as actual, closing(
            connect_target("127.0.0.1", port, reference, password, str(cert))) as expected:
        check_identity(actual, db, port)
        check_identity(expected, reference, port)
        actual.execute("SET LOCAL ROLE xaciona_owner")
        expected.execute("SET LOCAL ROLE xaciona_owner")
        report = compare_schema(actual, expected)
        write_report(output / "schema-integrity.json", report)
        if report["status"] != "passed":
            raise RuntimeError("Schema integrity comparison failed")


def run(output: Path, pg_bin: Path, openssl: Path, *, security: bool = False) -> int:
    import psycopg
    from psycopg import sql
    from psycopg.rows import dict_row
    from tools.database_migration.pg4_preflight import run_preflight
    from tools.database_migration.pg4_accounts import run_pg42_migration
    from tools.database_migration.pg4_account_state import run_account_state_migration
    from tools.database_migration.pg4_account_state import _write_report as write_account_report
    from tools.database_migration.pg5_preflight import run_pg5_preflight
    from tools.database_migration.pg5_messaging import run_pg5_migration
    from tools.database_migration.pg5_messaging import _write_report as write_messaging_report
    from tools.database_migration.pg6_files_polls import run_pg6, _write_report as write_files_report
    from app.database.backends.postgresql import PostgreSQLBackend
    from app.database.backends.postgresql_migrations import initialize_postgresql_schema_and_migrations
    from app.database.backends.sqlite import SQLiteBackend
    from app.database.backends.sqlite_migrations import initialize_sqlite_schema_and_migrations
    from app.database.config import load_database_settings
    from argon2 import PasswordHasher

    output = output.absolute()
    output.mkdir(mode=0o700, parents=False, exist_ok=False)
    source_data, target_data = output / "source-data", output / "target-data"
    source_data.mkdir()
    target_data.mkdir()
    source_files, source_tmp = source_data / "files", source_data / "uploads_tmp"
    target_files, target_tmp = target_data / "files", target_data / "uploads_tmp"
    source_files.mkdir()
    source_tmp.mkdir()
    target_files.mkdir()
    target_tmp.mkdir()
    data = output / "cluster"
    pwfile = output / "temporary-password"
    cert = output / "server.crt"
    key = output / "server.key"
    admin_password, migrator_password, app_password = (secrets.token_urlsafe(32) for _ in range(3))
    db = "xaciona_pg42_rehearsal_" + secrets.token_hex(6) + "_test"
    suffix = ".exe" if os.name == "nt" else ""
    initdb, pg_ctl = (str(pg_bin / (name + suffix)) for name in ("initdb", "pg_ctl"))
    started = False
    stage = "initialization"
    original_env = os.environ.copy()
    started_at = time.perf_counter()
    try:
        # Clear libpq and application configuration before the first connection.
        runtime_keys = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "HOME", "USERPROFILE"}
        for name in list(os.environ):
            if name.upper() not in runtime_keys:
                del os.environ[name]
        with pwfile.open("x", encoding="utf-8") as stream:
            stream.write(admin_password + "\n")
        try:
            run_command([initdb, "-D", str(data), "-U", "rehearsal_admin", "--auth-host=scram-sha-256",
                         "--auth-local=scram-sha-256", "--pwfile", str(pwfile)])
        finally:
            pwfile.unlink(missing_ok=True)
        run_command([str(openssl), "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                     "-keyout", str(key), "-out", str(cert), "-subj", "/CN=127.0.0.1",
                     "-addext", "subjectAltName=IP:127.0.0.1"])
        # PostgreSQL reads these only from this newly created cluster.
        (data / "server.crt").write_bytes(cert.read_bytes())
        (data / "server.key").write_bytes(key.read_bytes())
        with (data / "postgresql.conf").open("a", encoding="utf-8") as stream:
            stream.write("\nssl = on\nlisten_addresses = '127.0.0.1'\n")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        stage = "cluster_start"
        run_command([pg_ctl, "-D", str(data), "-l", str(output / "postgres.log"), "-w", "start",
                     "-o", f"-p {port}"])
        started = True
        connection = dict(host="127.0.0.1", hostaddr="127.0.0.1", port=port, user="rehearsal_admin",
                          password=admin_password, sslmode="verify-full", sslrootcert=str(cert),
                          autocommit=True, row_factory=dict_row)
        stage = "provision_disposable_database"
        with psycopg.connect(dbname="postgres", **connection) as admin:
            actual = admin.execute("SHOW data_directory").fetchone()["data_directory"]
            if Path(actual).resolve() != data.resolve():
                raise RuntimeError("Unexpected cluster identity")
            system_identifier = str(admin.execute("SELECT system_identifier FROM pg_control_system()").fetchone()["system_identifier"])
            admin.execute("CREATE ROLE xaciona_owner NOLOGIN")
            admin.execute(sql.SQL("CREATE ROLE xaciona_migrator LOGIN NOINHERIT PASSWORD {}").format(sql.Literal(migrator_password)))
            admin.execute(sql.SQL("CREATE ROLE xaciona_app LOGIN NOINHERIT PASSWORD {}").format(sql.Literal(app_password)))
            admin.execute("GRANT xaciona_owner TO xaciona_migrator")
            admin.execute(sql.SQL("CREATE DATABASE {} OWNER xaciona_owner").format(sql.Identifier(db)))
        with psycopg.connect(dbname=db, **connection) as admin:
            if admin.execute("SELECT current_database() AS db").fetchone()["db"] != db:
                raise RuntimeError("Unexpected database identity")
            admin.execute("CREATE SCHEMA xaciona AUTHORIZATION xaciona_owner")
            admin.execute((ROOT / "app/database/backends/postgresql_schema.sql").read_text(encoding="utf-8"), prepare=False)
            admin.execute("RESET ROLE")
            admin.execute("GRANT USAGE ON SCHEMA xaciona TO xaciona_app")
            admin.execute(sql.SQL("REVOKE TEMP ON DATABASE {} FROM PUBLIC").format(sql.Identifier(db)))
            admin.execute("GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA xaciona TO xaciona_app")
            admin.execute("REVOKE ALL ON xaciona.xaciona_schema_migrations FROM xaciona_app")
            admin.execute("REVOKE ALL ON xaciona.security_events,xaciona.security_audit_events,"
                          "xaciona.security_audit_checkpoints,xaciona.security_audit_chain_state,"
                          "xaciona.security_audit_alerts FROM xaciona_app")
            admin.execute("GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA xaciona TO xaciona_app")
        # Explicit settings are confined to this process and restored on exit.
        os.environ.update({"XACIONA_DB_BACKEND": "postgresql", "XACIONA_DB_HOST": "127.0.0.1",
                           "XACIONA_DB_PORT": str(port), "XACIONA_DB_NAME": db, "XACIONA_DB_USER": "xaciona_migrator",
                           "XACIONA_DB_PASSWORD": migrator_password, "XACIONA_DB_SSL_MODE": "verify-full",
                           "XACIONA_DB_SSL_ROOT_CERT": str(cert), "PGSSLROOTCERT": str(cert),
                           "XACIONA_REHEARSAL_PASSWORD": migrator_password,
                           "XACIONA_MIGRATOR_DB_PASSWORD": migrator_password,
                           "XACIONACHAT_DATA": str(target_data), "XACIONA_DISABLE_BACKGROUND_MAINTENANCE": "true"})
        if security:
            # Set only after the freshly created cluster's data_directory was verified.
            os.environ["XACIONA_PG7_DISPOSABLE_PORT"] = str(port)
        stage = "schema_migrations"
        backend = PostgreSQLBackend(load_database_settings())
        with backend.transaction() as conn:
            if security:
                from app.database.backends.postgresql_migrations import POSTGRESQL_MIGRATIONS
                initialize_postgresql_schema_and_migrations(conn, backend, migrations=POSTGRESQL_MIGRATIONS[:2])
            else:
                initialize_postgresql_schema_and_migrations(conn, backend)
        backend.close()
        stage = "synthetic_snapshot"
        seed_data = output / "seed-data" if security else source_data
        seed_data.mkdir(exist_ok=True)
        sqlite_backend = SQLiteBackend(load_database_settings({"XACIONA_DB_BACKEND": "sqlite", "XACIONACHAT_DATA": str(seed_data)}))
        source = sqlite_backend.settings.sqlite_path
        with closing(sqlite_backend.connect()) as conn:
            initialize_sqlite_schema_and_migrations(conn, sqlite_backend)
            synthetic_password = secrets.token_urlsafe(24)
            password_hash = PasswordHasher().hash(synthetic_password)
            conn.execute("INSERT INTO users(id,username,display_name,password_hash,is_admin,created_at) "
                         "VALUES (1,'synthetic_manager','Synthetic Manager',?,0,1)", (password_hash,))
            conn.execute("INSERT INTO users(id,username,display_name,password_hash,created_at) "
                         "VALUES (2,'synthetic_member','Synthetic Member',?,1),"
                         "(3,'synthetic_outsider','Synthetic Outsider',?,1)", (password_hash, password_hash))
            conn.execute("INSERT INTO groups(id,name,kind,created_by,created_at) VALUES (1,'Synthetic Group','chat',1,1)")
            conn.execute("INSERT INTO members(group_id,user_id,role) VALUES (1,1,'admin'),(1,2,'member')")
            conn.execute("INSERT INTO user_settings(user_id) VALUES (1),(2),(3)")
            conn.execute("INSERT INTO messages(id,group_id,user_id,body,created_at) VALUES (1,1,1,'Synthetic message',1)")
            payload = b"Synthetic rehearsal attachment\n" * 100
            file_id = secrets.token_hex(16)
            (source_files / file_id).write_bytes(payload)
            conn.execute("INSERT INTO files(id,group_id,uploader_id,name,size,mime,created_at) "
                         "VALUES (?,1,1,'sample.txt',?,'text/plain',1)", (file_id, len(payload)))
            conn.execute("INSERT INTO messages(id,group_id,user_id,body,file_id,created_at) VALUES (2,1,1,'',?,1)", (file_id,))
            conn.execute("INSERT INTO messages(id,group_id,user_id,body,created_at) VALUES (3,1,1,'Synthetic poll',1)")
            conn.execute("INSERT INTO polls(id,message_id,question,created_at) VALUES (1,3,'Synthetic question',1)")
            conn.execute("INSERT INTO poll_options(id,poll_id,label,position) VALUES (1,1,'A',0),(2,1,'B',1)")
            conn.execute("INSERT INTO poll_votes(poll_id,option_id,user_id,created_at) VALUES (1,1,2,1)")
            conn.execute("INSERT OR REPLACE INTO security_state(key,value,updated_at) VALUES ('bootstrap_completed','1',1)")
            conn.execute("INSERT OR REPLACE INTO server_settings(key,value,updated_at,updated_by_user_id) "
                         "VALUES ('storage_limit_gb','12',1,1)")
            conn.commit()
        raw_snapshot = source_data / "raw-snapshot.sqlite"
        snapshot = source_data / ("officechat.db" if security else "snapshot.sqlite")
        if security:
            fixture_env = {k: v for k, v in os.environ.items() if k.upper() in runtime_keys}
            fixture_env.update(XACIONA_DB_BACKEND="sqlite", XACIONACHAT_DATA=str(seed_data),
                               XACIONA_DISABLE_BACKGROUND_MAINTENANCE="true", XACIONA_ALLOWED_HOSTS="testserver,localhost")
            stage = "pg7_synthetic_fixture"
            run_command([sys.executable, str(ROOT / "scripts/database/pg7_synthetic_fixture.py"), str(seed_data)], env=fixture_env)
            # Exercise the populated PG-5/PG-6 tables in the same isolated rehearsal.
            upload_id = secrets.token_hex(16)
            partial = b"Synthetic partial upload"
            (source_tmp / upload_id).write_bytes(partial)
            with closing(sqlite_backend.connect()) as conn:
                conn.execute("INSERT INTO groups(id,name,kind,created_by,created_at) VALUES (2,'dm:1:2','dm',1,1)")
                conn.execute("INSERT INTO members(group_id,user_id,role) VALUES (2,1,'admin'),(2,2,'member')")
                conn.execute("INSERT INTO messages(id,group_id,user_id,body,created_at) VALUES (4,2,2,'Synthetic direct message',2)")
                conn.execute("INSERT INTO conversation_user_state(user_id,group_id,last_read_message_id,updated_at) VALUES (1,2,4,2)")
                conn.execute("INSERT INTO message_reactions(message_id,user_id,emoji,created_at) VALUES (1,2,'like',2)")
                conn.execute("INSERT INTO message_stars(message_id,user_id,created_at) VALUES (1,1,2)")
                conn.execute("INSERT INTO message_reports(message_id,user_id,created_at) VALUES (1,2,2)")
                conn.execute("INSERT INTO message_user_deletions(message_id,user_id,deleted_at) VALUES (1,1,2)")
                conn.execute("INSERT INTO message_user_hidden(message_id,user_id,hidden_at) VALUES (4,1,2)")
                conn.execute("INSERT INTO uploads(id,user_id,group_id,name,size,received,created_at) VALUES (?,2,1,'partial.txt',?,?,2)",
                             (upload_id, len(partial) + 10, len(partial)))
                now = int(time.time())
                conn.execute("INSERT INTO file_upload_approval_requests(id,user_id,group_id,name,size,extension,reason_code,reason,created_at,request_expires_at) "
                             "VALUES (?,2,1,'pending.txt',10,'.txt','synthetic','Synthetic approval',?,?)",
                             (secrets.token_hex(16), now, now + 86400))
                conn.commit()
            for name in ("audit.key", "rate_limit.key", "totp.key"):
                with (source_data / name).open("xb") as dst:
                    dst.write((seed_data / name).read_bytes())
            os.environ["XACIONA_SYNTHETIC_RATE_KEY"] = str(source_data / "rate_limit.key")
            stage = "source_maintenance_shutdown"
            run_command([sys.executable, "-m", "scripts.database.pg10_maintenance_probe",
                         str(output / "maintenance.marker"), str(output / "source-maintenance.json")], env=fixture_env)
        write_report(output / "source-inventory.json", create_snapshot(source, raw_snapshot))
        write_report(output / "prepared-inventory.json", prepare_snapshot(raw_snapshot, snapshot))
        from tools.database_migration.pg10_journal import MigrationJournal
        journal = MigrationJournal(output / "migration-journal.jsonl")

        def on_stage(value):
            nonlocal stage
            stage = value
            journal.enter(value)

        def synthetic_runtime_probe(module, report):
            quota_probe = security and module in {
                "tools.database_migration.pg5_runtime_acceptance", "tools.database_migration.pg6_runtime_acceptance"
            }
            if quota_probe:
                with closing(connect_target("127.0.0.1", port, db, migrator_password, str(cert), writable=True)) as conn:
                    identity = conn.execute("SELECT current_database() AS db, "
                                            "(SELECT system_identifier::text FROM pg_control_system()) AS system_id").fetchone()
                    if identity["db"] != db or identity["system_id"] != str(system_identifier):
                        raise RuntimeError("Unexpected synthetic probe target")
                    conn.execute("SET LOCAL ROLE xaciona_owner")
                    count = conn.execute("SELECT count(*) AS n FROM xaciona.rate_limit_buckets WHERE scope IN "
                                         "('websocket_send_user','websocket_send_session')").fetchone()["n"]
                    if count:
                        raise RuntimeError("Synthetic quota probe requires empty target scopes")
            result = runtime_probe(module, report)
            if quota_probe and result["status"] == "passed":
                # Runtime sends create quota buckets before PG-7 imports the source
                # buckets. Remove only this fresh rehearsal's probe-only rows.
                with closing(connect_target("127.0.0.1", port, db, migrator_password, str(cert), writable=True)) as conn:
                    identity = conn.execute("SELECT current_database() AS db, "
                                            "(SELECT system_identifier::text FROM pg_control_system()) AS system_id").fetchone()
                    if identity["db"] != db or identity["system_id"] != str(system_identifier):
                        raise RuntimeError("Unexpected synthetic cleanup target")
                    conn.execute("SET LOCAL ROLE xaciona_owner")
                    conn.execute("DELETE FROM xaciona.rate_limit_buckets WHERE scope IN "
                                 "('websocket_send_user','websocket_send_session')")
                    conn.commit()
            return result

        from tools.database_migration.pg10_engine import migrate_core
        migrate_core(output=output, snapshot=snapshot, source_data=source_data, target_data=target_data,
                     db=db, port=port, cert=cert, app_password=app_password,
                     migrator_password=migrator_password, expected_system_identifier=system_identifier,
                     security=security, on_stage=on_stage,
                     permission_window=pg6_permission_window, runtime_probe=synthetic_runtime_probe,
                     write_report=write_report)
        if security:
            on_stage("pg7_security")
            prepare_pg7_permissions("127.0.0.1", port, db, migrator_password, cert)
            from tools.database_migration.pg10_security_rehearsal import run_security
            run_security(output=output, source=snapshot, source_data=source_data, target_data=target_data,
                         database=db, port=port, cert=cert, app_password=app_password,
                         migrator_password=migrator_password)
            os.environ.update(XACIONA_DB_NAME=db, XACIONA_DB_USER="xaciona_migrator",
                              XACIONA_DB_PASSWORD=migrator_password, XACIONACHAT_DATA=str(target_data))
            on_stage("pg7_crypto_and_schema")
            verify_security_evidence(output, snapshot, target_data, db, port, cert, migrator_password,
                                     connection, data)
        on_stage("reconciliation")
        pg4_evidence = json.loads((output / "pg43-apply.json").read_text(encoding="utf-8"))
        cutoff = pg4_evidence.get("integrity_reference", {}).get("snapshot_cutoff_epoch")
        if (pg4_evidence.get("phase") != "PG-4.3-4.6" or pg4_evidence.get("status") != "passed"
                or pg4_evidence.get("target", {}).get("database") != db or type(cutoff) is not int):
            raise RuntimeError("Verified migration cutoff required")
        with closing(open_source(snapshot)) as src, closing(connect_target(
            "127.0.0.1", port, db, migrator_password, str(cert))) as target:
            gate = inspect_target(target, "127.0.0.1", port, db, require_empty=False,
                                  migration_limit=4 if security else None)
            result = reconcile(src, target, session_cutoff=cutoff)
            write_report(output / "reconciliation.json", result)
            if gate["status"] != "passed" or result["status"] != "passed":
                raise RuntimeError("Reconciliation blocked")
            if security:
                from tools.database_migration.pg7_rehearsal_evidence import sequence_checks
                target.execute("SET LOCAL ROLE xaciona_owner")
                sequences = sequence_checks(target, advance=False)
                write_report(output / "target-sequence-integrity.json", sequences)
                if sequences["status"] != "passed":
                    raise RuntimeError("Target sequence verification blocked")
        on_stage("backup_restore")
        dump = output / "synthetic-xaciona.dump"
        pg_env = dict(os.environ, PGPASSWORD=migrator_password, PGSSLMODE="verify-full", PGSSLROOTCERT=str(cert))
        dump_bin = str(pg_bin / ("pg_dump" + suffix))
        restore_bin = str(pg_bin / ("pg_restore" + suffix))
        common = ["-h", "127.0.0.1", "-p", str(port), "-U", "xaciona_migrator", "--role=xaciona_owner"]
        run_command([dump_bin, *common, "-d", db, "-Fc", "-n", "xaciona", "-f", str(dump)], env=pg_env)
        backup = inventory_custom_backup(dump)
        verified = inventory_custom_backup(dump, backup["sha256"])
        if not verified["checksum_verified"]:
            raise RuntimeError("Backup checksum failed")
        restore_db = "xaciona_pg42_rehearsal_" + secrets.token_hex(6) + "_test"
        with psycopg.connect(dbname="postgres", **connection) as admin:
            actual = admin.execute("SHOW data_directory").fetchone()["data_directory"]
            if Path(actual).resolve() != data.resolve():
                raise RuntimeError("Unexpected restore cluster")
            admin.execute(sql.SQL("CREATE DATABASE {} OWNER xaciona_owner").format(sql.Identifier(restore_db)))
            admin.execute(sql.SQL("REVOKE TEMP ON DATABASE {} FROM PUBLIC").format(sql.Identifier(restore_db)))
        run_command([restore_bin, *common, "-d", restore_db, "--no-owner", "--exit-on-error", str(dump)], env=pg_env)
        with closing(open_source(snapshot)) as src, closing(connect_target(
                "127.0.0.1", port, restore_db, migrator_password, str(cert))) as restored:
            restore_gate = inspect_target(restored, "127.0.0.1", port, restore_db, require_empty=False,
                                          migration_limit=4 if security else None)
            restore_result = reconcile(src, restored, session_cutoff=cutoff)
            if restore_gate["status"] != "passed" or restore_result["status"] != "passed":
                raise RuntimeError("Restored database reconciliation blocked")
        recovery_evidence = {}
        if security:
            on_stage("security_recovery")
            import hashlib
            import shutil
            from tools.database_migration.pg7_integrity import verify_restored_database
            from tools.database_migration.pg7_rehearsal_evidence import check_identity, sequence_checks
            from tools.database_migration.pg7_synthetic_windows import assess
            recovery = output / "recovery-data"
            recovery.mkdir()
            for name in ("audit.key", "rate_limit.key", "totp.key"):
                with (recovery / name).open("xb") as dst:
                    dst.write((target_data / name).read_bytes())
            shutil.copytree(target_files, recovery / "files")
            shutil.copytree(target_tmp, recovery / "uploads_tmp")
            def file_inventory(root):
                result = {}
                for path in root.rglob("*"):
                    if path.is_file():
                        with path.open("rb") as stream:
                            result[str(path.relative_to(root))] = hashlib.file_digest(stream, "sha256").digest()
                return result
            files_match = (file_inventory(target_files) == file_inventory(recovery / "files")
                           and file_inventory(target_tmp) == file_inventory(recovery / "uploads_tmp"))
            acl = assess({name: recovery / name for name in ("audit.key", "rate_limit.key", "totp.key")})
            if not files_match or any(a["reparse_point"] or a["unexpected_allow_count"] for a in acl.values()):
                raise RuntimeError("Recovery storage verification failed")
            os.environ.update(XACIONA_DB_NAME=restore_db, XACIONACHAT_DATA=str(recovery))
            try:
                recovery_evidence = verify_restored_database(target_database=restore_db, staging_data_dir=recovery)
                with closing(connect_target("127.0.0.1", port, restore_db, migrator_password, str(cert), writable=True)) as restored:
                    check_identity(restored, restore_db, port)
                    restored.execute("SET LOCAL ROLE xaciona_owner")
                    sequences = sequence_checks(restored)
                    restored.rollback()
                write_report(output / "sequence-integrity.json", sequences)
                if recovery_evidence["status"] != "passed" or sequences["status"] != "passed":
                    raise RuntimeError("Security recovery verification failed")
            finally:
                os.environ.update(XACIONA_DB_NAME=db, XACIONACHAT_DATA=str(target_data))
        write_report(output / "backup-restore.json", {"status": "passed", "backup": verified,
                     "database_restore_verified": True, "restored_tables_matched": len(restore_result["tables"]),
                     "filesystem_and_keys_restored": security,
                     **({"security_recovery": recovery_evidence, "filesystem_matches": True} if security else {})})
        if security:
            on_stage("pg7_runtime")
            from tools.database_migration.pg10_security_rehearsal import _runtime
            for phase in ("continuity", "pg77", "pg78"):
                _runtime(phase, output, db, target_data, app_password, migrator_password)
            on_stage("cutover_runtime_rehearsal")
            cutover_env = {k: v for k, v in os.environ.items() if k.upper() in runtime_keys}
            cutover_env.update(XACIONA_DB_BACKEND="postgresql", XACIONA_DB_HOST="127.0.0.1",
                XACIONA_DB_PORT=str(port), XACIONA_DB_NAME=db, XACIONA_DB_USER="xaciona_app",
                XACIONA_DB_PASSWORD=app_password, XACIONA_DB_SSL_MODE="verify-full",
                XACIONA_DB_SSL_ROOT_CERT=str(cert), XACIONACHAT_DATA=str(target_data),
                XACIONA_DISABLE_BACKGROUND_MAINTENANCE="true", XACIONA_ALLOWED_HOSTS="testserver,localhost,127.0.0.1",
                XACIONA_PG10_SYNTHETIC_REHEARSAL="1", XACIONA_PG10_SYSTEM_ID=system_identifier,
                XACIONA_PG10_VERIFY_PASSWORD=migrator_password, XACIONA_PG10_SYNTHETIC_PASSWORD=synthetic_password)
            subprocess.run([sys.executable, "-m", "scripts.database.pg10_cutover_probe", str(output / "cutover-runtime.json")],
                           env=cutover_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=90)
        import psutil
        memory = psutil.Process().memory_info()
        write_report(output / "run.json", {"status": "passed", "scope": "synthetic PG-4 through PG-7" if security else "synthetic PG-4 through PG-6 and PG-10 setting; PG-7 security data empty",
                                           "elapsed_seconds": round(time.perf_counter() - started_at, 3),
                                           "parent_peak_working_set_bytes": getattr(memory, "peak_wset", None),
                                           "production_cutover_authorized": False})
        journal.finish()
        return 0
    except Exception as exc:
        if "journal" in locals() and not journal._stream.closed:
            journal.finish(error_type=type(exc).__name__)
        frames = [{"file": Path(f.filename).name, "function": f.name, "line": f.lineno}
                  for f in traceback.extract_tb(exc.__traceback__)]
        cause = exc.__cause__
        if cause is not None:
            frames.extend({"file": Path(f.filename).name, "function": f.name, "line": f.lineno}
                          for f in traceback.extract_tb(cause.__traceback__))
        write_report(output / "run.json", {"status": "blocked", "stage": stage, "error_type": type(exc).__name__,
                                           "cause_type": type(cause).__name__ if cause else None,
                                           "frames": frames, "production_cutover_authorized": False})
        return 1
    finally:
        os.environ.clear()
        os.environ.update(original_env)
        if started:
            run_command([pg_ctl, "-D", str(data), "-m", "fast", "-w", "stop"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New directory under the workspace")
    parser.add_argument("--pg-bin", type=Path, required=True)
    parser.add_argument("--openssl", type=Path, required=True)
    parser.add_argument("--run", action="store_true", required=True, help="Authorize creation of a disposable cluster")
    parser.add_argument("--security", action="store_true", help="Run the synthetic WP-5 security rehearsal")
    args = parser.parse_args()
    if not args.output.resolve().is_relative_to(ROOT):
        parser.error("Output must be inside the workspace.")
    if args.security and not args.output.resolve().is_relative_to(ROOT / "artifacts"):
        parser.error("WP-5 output must be inside artifacts.")
    result = run(args.output, args.pg_bin.resolve(), args.openssl.resolve(), security=args.security)
    print("Disposable rehearsal " + ("passed." if result == 0 else "blocked. See run.json."))
    return result


if __name__ == "__main__":
    raise SystemExit(main())
