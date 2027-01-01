"""Exercise PG-11 on a new private PostgreSQL 18 cluster with synthetic state."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import sys
import time
from unittest.mock import patch

from scripts.database.pg95_disposable import private_cluster, private_test_directory, clean_environment, command
from scripts.database.pg95_load import free_port
from tools.database_backup import manager, wal


def exercise(pg_bin, openssl):
    import psycopg
    from psycopg import sql
    result = {"phase": "PG-11", "status": "failed", "production_acceptance": False}
    stage = "private_cluster"
    try:
        with private_cluster(pg_bin, openssl, 3, wal_archive=True, retain_root=True) as (env, identity):
            root = identity["root"]
            result["retained_private_artifacts"] = root.name
            stage = "synthetic_security_and_file_seed"
            import sys
            command([sys.executable, "-m", "scripts.database.pg11_synthetic_seed"], env)
            store = root / "backup-store"
            private_test_directory(store)
            recipient, key = root / "recipient.crt", root / "recipient.key"
            command([str(openssl), "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                     "-keyout", str(key), "-out", str(recipient), "-subj", "/CN=synthetic-pg11"], clean_environment())
            with psycopg.connect(dbname="postgres", **identity["admin"]) as conn:
                system = str(conn.execute("SELECT system_identifier FROM pg_control_system()").fetchone()[0])
                backup_password = secrets.token_urlsafe(32)
                conn.execute(sql.SQL("CREATE ROLE xaciona_backup LOGIN REPLICATION INHERIT NOSUPERUSER "
                                     "NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD {}").format(sql.Literal(backup_password)))
                conn.execute("GRANT pg_read_all_data, pg_monitor TO xaciona_backup")
                restore_db = "xaciona_pg11_restore_" + secrets.token_hex(6) + "_test"
                conn.execute(sql.SQL("CREATE DATABASE {} OWNER xaciona_owner").format(sql.Identifier(restore_db)))
            suffix = ".exe" if os.name == "nt" else ""
            tools = {name: str(pg_bin / (name + suffix)) for name in
                     ("pg_dump", "pg_restore", "pg_basebackup", "pg_verifybackup")}
            tools["openssl"] = str(openssl)
            base_conn = {"host": "127.0.0.1", "port": identity["port"], "database": identity["database"],
                         "user": "xaciona_backup", "ca": str(root / "server.crt")}
            target = dict(base_conn, user="rehearsal_admin", database=restore_db, system_identifier=system)
            config = {"storage_root": str(store), "connection": base_conn, "restore_connection": target,
                      "verification_connection": dict(target, user="xaciona_migrator"),
                      "runtime_connection": dict(target, user="xaciona_app"),
                      "runtime_probe": {"first": "pg95_user_0", "second": "pg95_user_1", "group": "PG95 workload"},
                      "application_data": env["XACIONA_DATA"], "recipient_certificate": str(recipient),
                      "tools": tools, "schedule": {"interval_seconds": 3600, "approval_reference": "synthetic-test"},
                      "monitoring": {"max_backup_age_seconds": 3600, "min_free_bytes": 0},
                      "physical_storage_encryption_approval": "synthetic-disposable-data-only",
                      "wal_archive_directory": str(root / "wal-archive")}
            password_env = {**clean_environment(), "XACIONA_BACKUP_PASSWORD": backup_password,
                            "XACIONA_BACKUP_RESTORE_PASSWORD": identity["admin"]["password"],
                            "XACIONA_BACKUP_VERIFY_PASSWORD": identity["migrator_password"],
                            "XACIONA_BACKUP_RUNTIME_PASSWORD": env["XACIONA_DB_PASSWORD"],
                            "XACIONA_BACKUP_PROBE_PASSWORD": env["XACIONA_PG95_PASSWORD"]}
            with patch.dict(os.environ, password_env, clear=True):
                stage = "logical_backup"
                backup = manager.scheduled(config, quiesced=True)
                result["backup"] = backup["status"]
                result["schedule"] = {"execution": backup["status"], "next_check": manager.scheduled(config)["status"]}
                result["manual_backup"] = manager.backup(config, quiesced=True)["status"]
                result["inventory"] = [e["status"] for e in manager.inventory(config)]
                result["retention"] = manager.retention(config)["status"]
                result["monitor"] = manager.monitor(config)["status"]
                stage = "restore"
                destination = root / "recovery-data"
                result["restore"] = manager.restore(config, backup["id"], destination, key=key)["status"]
                stage = "integrity"
                result["integrity"] = manager.verify_recovery(config, destination)
                if (result["integrity"]["totp_ciphertexts_decrypted"] < 1
                        or result["integrity"]["file_references"] < 1):
                    raise RuntimeError("Recovery fixture coverage is incomplete")
                stage = "runtime"
                result["runtime"] = manager.verify_recovery(config, destination, runtime=True)
                stage = "physical_backup"
                base = wal.physical_backup(config)
                result["physical_backup"] = base["status"]
                stage = "pitr"
                result["pitr"] = pitr_probe(config, identity, base["base_backup"], pg_bin, root)
                result["wal_configuration"] = wal.validate_configuration(config)
                if result["wal_configuration"]["status"] != "passed":
                    raise RuntimeError("WAL configuration verification failed")
                stage = "failure_boundaries"
                from tools.database_backup.storage import BackupError
                options = manager.connection_options(config)
                for name, overrides in (
                    ("invalid_certificate", {"sslrootcert": str(recipient)}),
                    ("incorrect_credential", {"password": secrets.token_urlsafe(32)}),
                ):
                    try:
                        with psycopg.connect(**dict(options, **overrides)):
                            pass
                    except psycopg.OperationalError:
                        result[name] = "rejected"
                    else:
                        raise RuntimeError("Invalid connection was accepted")
                missing_destination = root / "missing-key-recovery"
                try:
                    manager.restore(config, backup["id"], missing_destination, key=root / "missing.key")
                except (OSError, BackupError):
                    result["missing_recovery_key"] = "rejected"
                else:
                    raise RuntimeError("Missing recovery key was accepted")
                if missing_destination.exists():
                    raise RuntimeError("Missing recovery key created a destination")
                stage = "backup_failure"
                with patch.object(manager, "cms_encrypt", side_effect=BackupError("Synthetic failure")):
                    try:
                        manager.backup(config)
                    except BackupError:
                        pass
                    else:
                        raise RuntimeError("Backup failure was not detected")
                result["failure_detected"] = any(e["status"] == "incomplete" for e in manager.inventory(config))
                result["failure_monitor"] = manager.monitor(config)["status"]
                if not result["failure_detected"] or result["failure_monitor"] != "critical":
                    raise RuntimeError("Backup failure monitoring did not detect failure")
            result["status"] = "passed"
    except Exception as exc:
        import traceback
        result.update(failed_stage=stage, error_type=type(exc).__name__,
                      frames=[f"{Path(f.filename).name}:{f.lineno}" for f in traceback.extract_tb(exc.__traceback__)][-5:])
        if isinstance(exc, manager.RecoveryProbeError):
            result["probe_failure"] = exc.details
    return result


def pitr_probe(config, identity, base_id, pg_bin, root):
    import psycopg
    from tools.database_backup.storage import run_tool
    point = "pg11_" + secrets.token_hex(8)
    with psycopg.connect(dbname="postgres", **identity["admin"]) as conn:
        conn.execute("CREATE TABLE pg11_pitr_probe (id integer PRIMARY KEY)")
        conn.execute("INSERT INTO pg11_pitr_probe VALUES (1)")
        lsn = str(conn.execute("SELECT pg_create_restore_point(%s)", (point,)).fetchone()[0])
        conn.execute("INSERT INTO pg11_pitr_probe VALUES (2)")
        segment = conn.execute("SELECT pg_walfile_name(pg_current_wal_lsn())").fetchone()[0]
        conn.execute("SELECT pg_switch_wal()")
    archive = Path(config["wal_archive_directory"])
    deadline = time.monotonic() + 90
    while not (archive / segment).is_file() and time.monotonic() < deadline:
        time.sleep(1)
    if not (archive / segment).is_file():
        raise RuntimeError("Required WAL segment was not archived")
    destination = root / "pitr-recovery"
    port = free_port()
    wal.prepare_recovery(config, base_id, destination, point, port, root / "server.crt", root / "server.key")
    ctl = str(pg_bin / ("pg_ctl.exe" if os.name == "nt" else "pg_ctl"))
    started = False
    try:
        run_tool([ctl, "-D", str(destination), "-l", str(root / "pitr.log"), "-w", "start"], env=clean_environment())
        started = True
        opts = dict(identity["admin"], port=port)
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            with psycopg.connect(dbname="postgres", **opts) as conn:
                if conn.execute("SELECT pg_is_wal_replay_paused()").fetchone()[0]:
                    wal.recovery_point_status(conn, destination, lsn)
                    ids = [r[0] for r in conn.execute("SELECT id FROM pg11_pitr_probe ORDER BY id")]
                    if ids != [1]:
                        raise RuntimeError("Recovery point did not preserve expected state")
                    return {"status": "passed", "paused": True, "before_present": True, "after_absent": True}
            time.sleep(1)
        raise RuntimeError("Recovery target was not reached")
    finally:
        if started:
            run_tool([ctl, "-D", str(destination), "-m", "fast", "-w", "stop"], env=clean_environment())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, required=True)
    parser.add_argument("--openssl", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--run", action="store_true", required=True)
    args = parser.parse_args()
    from scripts.database.pg95_disposable import ROOT
    out = args.output.resolve()
    if not out.is_relative_to((ROOT / "artifacts").resolve()) or out.exists():
        parser.error("Output must be a new file under artifacts")
    out.parent.mkdir(parents=True, exist_ok=True)
    result = exercise(args.pg_bin.resolve(), args.openssl.resolve())
    with out.open("x", encoding="utf-8") as f:
        json.dump(result, f, indent=2, sort_keys=True)
        f.write("\n")
    print("PG-11 disposable integration: " + result["status"])
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
