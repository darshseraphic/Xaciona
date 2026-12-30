"""Owner-authorized, local-only orchestration of the existing PG-10 utilities.

The protected authorization file is an operator attestation. No live SQLite
connection, credential discovery, service changes, or production cutover occurs.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys

from . import pg10_representative_intake as intake


def _record(path: Path, root: Path) -> dict:
    return json.loads(intake._protect(path, root).read_text(encoding="utf-8"))


def prepare(authorization: Path, root: Path, capture: Path, run: Path) -> dict:
    """Validate a pinned capture, then prepare a new, protected migration copy."""
    authorization_sha256 = intake._sha(intake._protect(authorization, root))
    intake.verify_capture(authorization, root, capture)
    intake.snapshot(authorization, root, run)
    result = intake.validate(authorization, root, run)
    intake._require(result["status"] == "ready_for_owner_review", "source_validation_blocked")
    intake.prepare_migration_copy(authorization, root, run)
    result = intake.target_preflight(authorization, root, run)
    intake._require(result["status"] == "passed", "target_preflight_blocked")
    intake._require(intake._sha(intake._protect(authorization, root)) == authorization_sha256,
                    "authorization_changed_during_preparation")
    with (run / "handoff-prepared.json").open("x", encoding="utf-8") as stream:
        json.dump({"status": "prepared", "authorization_sha256": authorization_sha256}, stream, sort_keys=True)
    return {"status": "prepared", "migration_executed": False}


def _prepared_authorization(authorization: Path, root: Path, run: Path) -> Path:
    run = intake._protect(run, root, directory=True)
    prepared = _record(run / "handoff-prepared.json", root)
    intake._require(prepared.get("status") == "prepared" and prepared.get("authorization_sha256")
                    == intake._sha(intake._protect(authorization, root)), "prepared_authorization_mismatch")
    return run


def _inputs(authorization: Path, root: Path, capture: Path, run: Path) -> tuple[dict, Path]:
    auth = intake.load_authorization(authorization, root, "execute_migration")
    intake._require("stage_original_keys" in auth["allowed_actions"]
                    and "runtime_synthetic_probes" in auth["allowed_actions"]
                    and isinstance(auth.get("key_access_reference"), str)
                    and bool(auth["key_access_reference"].strip()), "original_key_access_required")
    recovery = intake._inside(root, auth.get("recovery_directory"), directory=True)
    import re
    intake._require(bool(re.fullmatch(r"xaciona_pg42_rehearsal_[0-9a-f]{12}_test",
                                      auth.get("target", {}).get("database", ""))),
                    "disposable_target_required")
    run = _prepared_authorization(authorization, root, run)
    intake.verify_capture(authorization, root, capture)
    intake._require(intake._offline_source(auth, root) == capture / "officechat.db", "capture_source_mismatch")
    source = intake._verified_snapshot(auth, root, run)
    copy = intake._protect(run / "migration-data" / "officechat.db", root)
    record = _record(run / "migration-copy.json", root)
    intake._require(record.get("status") == "passed"
                    and record.get("source_snapshot_sha256") == intake._sha(source)
                    and record.get("migration_copy_sha256") == intake._sha(copy)
                    and intake._readonly(copy), "migration_copy_identity_mismatch")
    # The owner provisions this bundle through the approved key mechanism.
    bundle = intake._inside(root, auth.get("key_bundle_directory"), directory=True)
    credential = intake._inside(root, auth.get("migrator_credential_reference"))
    intake._protect(credential, root)
    for left, right in ((recovery, run), (recovery, capture), (recovery, bundle), (bundle, run)):
        intake._require(not left.is_relative_to(right) and not right.is_relative_to(left),
                        "separate_protected_directories_required")
    for name in ("audit.key", "rate_limit.key", "totp.key"):
        intake._protect(bundle / name, root)
    intake._require(not (run / "migration-journal.jsonl").exists(), "fresh_attempt_required")
    return auth, copy


def verify_continuity(auth: dict, root: Path, source: Path, data: Path) -> dict:
    """Check the actual destination using the authorized staged original keys."""
    from app import audit
    from cryptography.fernet import Fernet, InvalidToken
    from .pg7_preflight import KEYS, _read_key, _validate_key_marker
    from .pg7_rehearsal_evidence import _AuditReader, sequence_checks, foreign_key_parity
    from .pg10_rehearsal import open_source

    old_key = audit.AUDIT_KEY_PATH
    audit.AUDIT_KEY_PATH = data / "audit.key"
    try:
        with closing(open_source(source)) as src, intake._readonly_target(auth, root) as conn:
            conn.execute("SET LOCAL ROLE xaciona_owner")
            conn.execute("SET LOCAL search_path TO xaciona, pg_catalog")
            chain = audit.verify_chain(_AuditReader(conn))
            marker = conn.execute("SELECT value FROM server_settings WHERE key='rate_limit_key_check'").fetchone()
            rate_ok = _validate_key_marker(_read_key(data / "rate_limit.key", "rate_limit"),
                marker["value"] if marker else None, KEYS["rate_limit"]["marker_domain"]) == "verified"
            cipher = Fernet((data / "totp.key").read_bytes())
            wrong = Fernet(Fernet.generate_key())
            totp_count = 0
            for row in conn.execute("SELECT id,totp_secret_enc,totp_pending_secret_enc FROM users "
                                    "WHERE totp_secret_enc IS NOT NULL OR totp_pending_secret_enc IS NOT NULL"):
                original = src.execute("SELECT totp_secret_enc,totp_pending_secret_enc FROM users WHERE id=?",
                                       (row["id"],)).fetchone()
                intake._require(original is not None, "totp_source_missing")
                for column in ("totp_secret_enc", "totp_pending_secret_enc"):
                    a, b = original[column], row[column]
                    intake._require((a is None) == (b is None), "totp_ciphertext_mismatch")
                    if a is None:
                        continue
                    intake._require(bytes(a) == bytes(b) and cipher.decrypt(bytes(a)) == cipher.decrypt(bytes(b)),
                                    "totp_ciphertext_mismatch")
                    try:
                        wrong.decrypt(bytes(b))
                    except InvalidToken:
                        pass
                    else:
                        raise intake.IntakeError("incorrect_totp_key_accepted")
                    totp_count += 1
            fk = foreign_key_parity(src, conn)
            sequences = sequence_checks(conn, advance=False)
            result = {"status": "passed" if chain.get("status") == "verified" and rate_ok
                      and fk["status"] == "passed" and sequences["status"] == "passed" else "blocked",
                      "audit_verified": chain.get("status") == "verified", "rate_key_verified": rate_ok,
                      "totp_ciphertexts_verified": totp_count, "foreign_keys": fk, "sequences": sequences}
            return result
    finally:
        audit.AUDIT_KEY_PATH = old_key


def child_environment(auth: dict, root: Path, run: Path, marker: str) -> dict[str, str]:
    """Construct a fresh environment; never pass through libpq or alert settings."""
    keys = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP",
            "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA"}
    env = {k: v for k, v in os.environ.items() if k.upper() in keys}
    target = auth["target"]
    cert = intake._inside(root, target["ca_certificate"])
    for key in ("XACIONA_REPRESENTATIVE_MIGRATOR_PASSWORD", "XACIONA_REPRESENTATIVE_APP_PASSWORD"):
        intake._require(bool(os.environ.get(key)), "approved_database_credentials_required")
        env[key] = os.environ[key]
    env.update(XACIONA_DB_BACKEND="postgresql", XACIONA_DB_HOST=target["host"],
               XACIONA_DB_PORT=str(target["port"]), XACIONA_DB_NAME=target["database"],
               XACIONA_DB_SSL_MODE="verify-full", XACIONA_DB_SSL_ROOT_CERT=str(cert),
               XACIONA_PG7_DISPOSABLE_PORT=str(target["port"]),
               XACIONA_HANDOFF_EXCLUDED_DATA_DIR=str(intake._configured_live_dir()),
               XACIONA_MIGRATOR_DB_PASSWORD=env["XACIONA_REPRESENTATIVE_MIGRATOR_PASSWORD"],
               XACIONA_PG_MIGRATOR_PASSWORD=env["XACIONA_REPRESENTATIVE_MIGRATOR_PASSWORD"],
               XACIONA_DISABLE_BACKGROUND_MAINTENANCE="true",
               XACIONA_ALLOWED_HOSTS="testserver,localhost,127.0.0.1",
               XACIONA_WP6_REPRESENTATIVE="1", XACIONA_WP6_SYNTHETIC_FIXTURE=marker,
               XACIONA_WP6_TARGET_DATABASE=target["database"],
               XACIONA_WP6_TARGET_PORT=str(target["port"]),
               XACIONA_WP6_TARGET_SYSTEM_ID=target["system_identifier"])
    return env


def align_probe_audit_sequence(auth: dict, root: Path) -> dict:
    """Align the disposable audit sequence after explicit-ID runtime probes.

    The audit chain allocates IDs under its own lock. Its explicit inserts do
    not advance PostgreSQL's identity sequence. Never lower a sequence.
    """
    from dataclasses import replace
    from app.database.config import load_database_settings
    from app.database.backends.postgresql import PostgreSQLBackend
    from .pg7_bulk_common import advance_sequence, sequence_snapshot

    target = auth["target"]
    with intake._readonly_target(auth, root):
        pass
    settings = load_database_settings()
    intake._require(settings.postgres_database == target["database"]
                    and settings.postgres_host == target["host"]
                    and settings.postgres_port == target["port"], "target_identity_mismatch")
    backend = PostgreSQLBackend(replace(settings, postgres_user="xaciona_migrator",
        postgres_password=os.environ["XACIONA_REPRESENTATIVE_MIGRATOR_PASSWORD"]))
    try:
        with backend.transaction() as conn:
            conn.execute("SET LOCAL ROLE xaciona_owner")
            identity = conn.execute("SELECT current_database(),session_user,host(inet_server_addr()),"
                "inet_server_port(),(SELECT system_identifier::text FROM pg_control_system())").fetchone()
            intake._require(tuple(identity[i] for i in range(5)) == (target["database"], "xaciona_migrator",
                target["host"], target["port"], target["system_identifier"]), "target_identity_mismatch")
            conn.execute("LOCK TABLE xaciona.security_audit_chain_state,xaciona.security_audit_events "
                         "IN SHARE ROW EXCLUSIVE MODE")
            before = sequence_snapshot(conn, "security_audit_events")
            intake._require(before["found"], "audit_sequence_missing")
            after = before if before["safe"] else advance_sequence(conn, "security_audit_events")
            return {"status": "passed", "alignment_required": not before["safe"], "next_value_safe": after["safe"]}
    finally:
        backend.close()


def runtime_checks(authorization: Path, root: Path, run: Path, *, retry: bool = False) -> dict:
    """Run existing PG-7 application probes in a fresh restricted-role process."""
    excluded = os.environ.get("XACIONA_HANDOFF_EXCLUDED_DATA_DIR", "")
    intake._require(bool(excluded) and Path(excluded).is_absolute(), "isolated_runtime_required")
    intake._WORKER_LIVE_EXCLUSION = Path(excluded)
    auth = intake.load_authorization(authorization, root, "execute_migration")
    intake._require("runtime_synthetic_probes" in auth["allowed_actions"], "runtime_approval_required")
    run = _prepared_authorization(authorization, root, run)
    intake._require(_record(run / "continuity-verification.json", root).get("status") == "passed",
                    "continuity_verification_required")
    with intake._readonly_target(auth, root):
        pass
    target = auth["target"]
    cert = intake._inside(root, target["ca_certificate"])
    intake._require(os.environ.get("XACIONA_DB_NAME") == target["database"]
                    and os.environ.get("XACIONA_DB_USER") == "xaciona_app"
                    and os.environ.get("XACIONA_DB_BACKEND") == "postgresql"
                    and os.environ.get("XACIONA_DB_HOST") == target["host"]
                    and os.environ.get("XACIONA_DB_PORT") == str(target["port"])
                    and os.environ.get("XACIONA_DB_SSL_MODE") == "verify-full"
                    and os.environ.get("XACIONA_DB_SSL_ROOT_CERT") == str(cert)
                    and os.environ.get("XACIONACHAT_DATA") == str(run / "target-data"),
                    "isolated_runtime_required")
    import psycopg
    with psycopg.connect(host=target["host"], hostaddr=target["host"], port=target["port"],
            dbname=target["database"], user="xaciona_app", password=os.environ["XACIONA_DB_PASSWORD"],
            sslmode="verify-full", gssencmode="disable", sslrootcert=str(cert), connect_timeout=10,
            options="-c default_transaction_read_only=on") as conn:
        row = conn.execute("SELECT current_database(),session_user,host(inet_server_addr()),inet_server_port(),"
            "(SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()),"
            "(SELECT system_identifier::text FROM pg_control_system())").fetchone()
        intake._require(row == (target["database"], "xaciona_app", target["host"], target["port"],
                                True, target["system_identifier"]), "runtime_target_identity_mismatch")
    from .pg7_runtime_acceptance import run_pg77
    from .pg7_integrity import run_pg78_concurrency
    suffix = "-retry" if retry else ""
    first_report, second_report = run / ("pg77" + suffix + ".json"), run / ("pg78" + suffix + ".json")
    intake._require(not first_report.exists() and not second_report.exists(), "runtime_report_already_exists")
    first = run_pg77(target_database=target["database"], staging_data_dir=run / "target-data",
                     pg75_verify_report=run / "pg75-verify_only.json",
                     pg76_verify_report=run / "pg76-verify_only.json", report_path=first_report)
    intake._require(first.get("status") == "passed", "pg77_blocked")
    second = run_pg78_concurrency(target_database=target["database"],
        pg76_verify_report=run / "pg76-verify_only.json", pg77_runtime_report=first_report,
        report_path=second_report, workers=4, events_per_worker=4)
    intake._require(second.get("status") == "passed", "pg78_blocked")
    alignment = align_probe_audit_sequence(auth, root)
    with (run / ("audit-sequence" + suffix + ".json")).open("x", encoding="utf-8") as stream:
        json.dump(alignment, stream, sort_keys=True)
    return {"status": "passed"}


def execute(authorization: Path, root: Path, capture: Path, run: Path) -> dict:
    auth, _ = _inputs(authorization, root, capture, run)
    marker = secrets.token_hex(12)
    env = child_environment(auth, root, run, marker)
    # The worker repeats the protected checks before connecting or writing.
    command = [sys.executable, "-m", "scripts.database.pg10_handoff", "_worker",
               "--protected-root", str(root), "--authorization", str(authorization),
               "--capture", str(capture), "--run", str(run)]
    result = subprocess.run(command, cwd=intake.ROOT, env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, check=False)
    return {"status": "passed" if result.returncode == 0 else "blocked",
            "execution_requested": True, "review_protected_journal": True}


@contextmanager
def _fixture(auth: dict, root: Path, marker: str, password: str, cert: Path):
    """Provision only uniquely named synthetic records on the pinned target."""
    from argon2 import PasswordHasher
    from .pg10_rehearsal import connect_target
    target = auth["target"]
    names = ["wp6_" + marker + "_" + suffix for suffix in ("a", "b", "c")]
    group = "wp6_" + marker
    with intake._readonly_target(auth, root):
        pass
    with closing(connect_target("127.0.0.1", target["port"], target["database"], password,
                                str(cert), writable=True)) as conn:
        conn.execute("SET LOCAL ROLE xaciona_owner")
        row = conn.execute("SELECT system_identifier::text AS id FROM pg_control_system()").fetchone()
        intake._require(row["id"] == target["system_identifier"], "target_identity_mismatch")
        digest = PasswordHasher().hash(secrets.token_urlsafe(32))
        ids = [conn.execute("INSERT INTO xaciona.users(username,display_name,password_hash,is_admin,created_at) "
                            "VALUES (%s,%s,%s,0,1) RETURNING id", (n, n, digest)).fetchone()["id"]
               for n in names]
        gid = conn.execute("INSERT INTO xaciona.groups(name,kind,created_by,created_at) "
                           "VALUES (%s,'chat',%s,1) RETURNING id", (group, ids[0])).fetchone()["id"]
        conn.execute("INSERT INTO xaciona.members(group_id,user_id,role) VALUES (%s,%s,'admin'),(%s,%s,'member')",
                     (gid, ids[0], gid, ids[1]))
        conn.commit()
    try:
        yield
    except BaseException:
        # Preserve the disposable target and fixture for investigation on failure.
        raise
    else:
        with closing(connect_target("127.0.0.1", target["port"], target["database"], password,
                                    str(cert), writable=True)) as conn:
            conn.execute("SET LOCAL ROLE xaciona_owner")
            row = conn.execute("SELECT system_identifier::text AS id FROM pg_control_system()").fetchone()
            intake._require(row["id"] == target["system_identifier"], "target_identity_mismatch")
            conn.execute("DELETE FROM xaciona.members WHERE group_id=%s AND user_id IN (%s,%s)",
                         (gid, ids[0], ids[1]))
            deleted = conn.execute("DELETE FROM xaciona.groups WHERE id=%s AND name=%s RETURNING id",
                                   (gid, group)).fetchone()
            intake._require(deleted is not None, "fixture_cleanup_mismatch")
            for uid, name in zip(ids, names):
                deleted = conn.execute("DELETE FROM xaciona.users WHERE id=%s AND username=%s RETURNING id",
                                       (uid, name)).fetchone()
                intake._require(deleted is not None, "fixture_cleanup_mismatch")
            conn.commit()


def worker(authorization: Path, root: Path, capture: Path, run: Path) -> dict:
    from .pg10_journal import MigrationJournal
    from .pg10_engine import migrate_core
    from .pg10_rehearsal import connect_target, open_source, reconcile
    from scripts.database.pg10_disposable_rehearsal import (
        pg6_permission_window, prepare_pg7_permissions, runtime_probe, write_report)
    # Freeze the original exclusion before configuring the isolated app runtime.
    intake._WORKER_LIVE_EXCLUSION = intake._configured_live_dir()
    auth, source = _inputs(authorization, root, capture, run)
    target = auth["target"]
    intake._require(os.environ.get("XACIONA_WP6_REPRESENTATIVE") == "1"
                    and len(os.environ.get("XACIONA_WP6_SYNTHETIC_FIXTURE", "")) == 24,
                    "isolated_worker_required")
    intake.target_preflight(authorization, root, run)
    intake._require(intake.validate(authorization, root, run)["status"] == "ready_for_owner_review",
                    "source_validation_blocked")
    cert = intake._inside(root, target["ca_certificate"])
    password = os.environ["XACIONA_REPRESENTATIVE_MIGRATOR_PASSWORD"]
    app_password = os.environ["XACIONA_REPRESENTATIVE_APP_PASSWORD"]
    data, dest = run / "migration-data", run / "target-data"
    bundle = intake._inside(root, auth["key_bundle_directory"], directory=True)
    journal = MigrationJournal(run / "migration-journal.jsonl")
    try:
        journal.enter("stage_approved_inputs")
        for name in ("audit.key", "rate_limit.key", "totp.key"):
            with (bundle / name).open("rb") as src, (data / name).open("xb") as dst:
                shutil.copyfileobj(src, dst)
            intake._protect(data / name, root)
        for name, field in (("files", "files_path"), ("uploads_tmp", "uploads_path")):
            original = intake._inside(root, auth[field], directory=True)
            before = intake.storage_tree(original)
            shutil.copytree(original, data / name)
            intake._protect(data / name, root, directory=True)
            intake._require(intake.storage_tree(data / name) == before
                            and intake.storage_tree(original) == before, "storage_copy_mismatch")
        dest.mkdir()
        intake._protect(dest, root, directory=True)
        (dest / "files").mkdir()
        (dest / "uploads_tmp").mkdir()
        os.environ["XACIONACHAT_DATA"] = str(dest)

        def probe(module, report):
            with _fixture(auth, root, os.environ["XACIONA_WP6_SYNTHETIC_FIXTURE"], password, cert):
                return runtime_probe(module, report)

        def permissions(host, port, db, pw, ca, *, restore):
            with intake._readonly_target(auth, root):
                pass
            pg6_permission_window(host, port, db, pw, ca, restore=restore)

        migrate_core(output=run, snapshot=source, source_data=data, target_data=dest,
                     db=target["database"], port=target["port"], cert=cert, app_password=app_password,
                     migrator_password=password, expected_system_identifier=target["system_identifier"],
                     security=True, on_stage=journal.enter, permission_window=permissions,
                     runtime_probe=probe, write_report=write_report)
        journal.enter("pg7_security")
        with intake._readonly_target(auth, root):
            pass
        prepare_pg7_permissions("127.0.0.1", target["port"], target["database"], password, cert)
        from .pg10_security_rehearsal import run_security
        run_security(output=run, source=source, source_data=data, target_data=dest,
                     database=target["database"], port=target["port"], cert=cert,
                     app_password=app_password, migrator_password=password,
                     representative_authorization=authorization, protected_root=root,
                     migrator_credential=intake._inside(root, auth["migrator_credential_reference"]))
        journal.enter("reconciliation")
        cutoff = _record(run / "pg43-apply.json", root)
        intake._require(cutoff.get("status") == "passed" and cutoff.get("phase") == "PG-4.3-4.6"
                        and cutoff.get("target", {}).get("database") == target["database"],
                        "pg4_cutoff_required")
        with intake._readonly_target(auth, root) as conn, closing(open_source(source)) as src:
            conn.execute("SET LOCAL ROLE xaciona_owner")
            conn.execute("SET LOCAL search_path TO xaciona, pg_catalog")
            result = reconcile(src, conn, session_cutoff=cutoff["integrity_reference"]["snapshot_cutoff_epoch"])
            from .pg7_rehearsal_evidence import reconcile_security
            security_result = reconcile_security(src, conn)
        write_report(run / "row-reconciliation.json", result)
        write_report(run / "security-reconciliation.json", security_result)
        intake._require(result["status"] == "passed" and security_result["status"] == "passed",
                        "reconciliation_failed")
        journal.enter("cryptographic_and_schema_verification")
        continuity = verify_continuity(auth, root, source, dest)
        write_report(run / "continuity-verification.json", continuity)
        intake._require(continuity["status"] == "passed", "continuity_verification_failed")
        journal.enter("pg7_runtime")
        env = dict(os.environ, XACIONA_DB_USER="xaciona_app", XACIONA_DB_PASSWORD=app_password,
                   XACIONACHAT_DATA=str(dest))
        command = [sys.executable, "-m", "scripts.database.pg10_handoff", "_runtime",
                   "--protected-root", str(root), "--authorization", str(authorization),
                   "--capture", str(capture), "--run", str(run)]
        result = subprocess.run(command, cwd=intake.ROOT, env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, check=False)
        intake._require(result.returncode == 0, "pg7_runtime_blocked")
        journal.finish()
    except BaseException as exc:
        journal.finish(error_type=type(exc).__name__)
        raise
    return {"status": "passed", "acceptance": "requires_crypto_runtime_and_recovery_review"}
