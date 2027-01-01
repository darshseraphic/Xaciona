"""Managed logical backups. Scheduling and retention never delete artifacts."""
from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile

from .storage import (BackupError, checked_path, protected_directory, protected_file, sha256, run_tool,
                      cms_encrypt, cms_decrypt)

ID = re.compile(r"[0-9]{8}T[0-9]{6}Z-[a-f0-9]{16}\Z")
KEYS = ("audit.key", "rate_limit.key", "totp.key")
MARKERS = (".xaciona-pg7-staging", ".xaciona-pg7-audit-chain-ready", ".xaciona-pg7-audit-chain-import-pending")


class RecoveryProbeError(BackupError):
    def __init__(self, details):
        super().__init__("Recovery probe failed")
        self.details = details


def now():
    return datetime.now(timezone.utc)


def write_json(path, value):
    with path.open("x", encoding="utf-8") as f:
        json.dump(value, f, sort_keys=True, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())


def read_json(path):
    return json.loads(checked_path(path).read_text(encoding="utf-8"))


def log(root, event, **fields):
    path = root / "events.jsonl"
    if path.exists() or path.is_symlink():
        checked_path(path)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"time": now().isoformat(), "event": event, **fields}, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())


def root_for(config):
    return protected_directory(Path(config["storage_root"]), config.get("allowed_sids", ()))


@contextlib.contextmanager
def exclusive(root):
    lock = root / ".backup-lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise BackupError("Backup lock exists; operator must investigate before removing it") from None
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(str(os.getpid()))
        yield
    finally:
        lock.unlink()


def connection_options(config, password_variable="XACIONA_BACKUP_PASSWORD"):
    if any(k.upper().startswith("PG") for k in os.environ):
        raise BackupError("Inherited libpq settings must be removed for backup operations")
    c = config["connection"]
    if not all(isinstance(c.get(k), str) and c[k] for k in ("host", "database", "user", "ca")):
        raise BackupError("Explicit host, database, user and CA are required")
    if password_variable == "XACIONA_BACKUP_PASSWORD" and c["user"].lower() in {
        "postgres", "xaciona_app", "xaciona_migrator", "xaciona_owner", "rehearsal_admin"
    }:
        raise BackupError("A dedicated backup identity is required")
    password = os.environ.get(password_variable)
    if not password:
        raise BackupError("Approved backup credential is missing")
    checked_path(Path(c["ca"]))
    port = c.get("port")
    if type(port) is not int or not 1 <= port <= 65535:
        raise BackupError("Invalid database port")
    return dict(host=c["host"], port=port, dbname=c["database"], user=c["user"], password=password,
                sslmode="verify-full", sslrootcert=c["ca"], gssencmode="disable", connect_timeout=10)


def tool_env(opts):
    env = {k: v for k, v in os.environ.items() if k.upper() in {"PATH", "SYSTEMROOT", "WINDIR"}}
    env.update(PGHOST=opts["host"], PGPORT=str(opts["port"]), PGDATABASE=opts["dbname"],
               PGUSER=opts["user"], PGPASSWORD=opts["password"], PGSSLMODE="verify-full",
               PGSSLROOTCERT=opts["sslrootcert"], PGGSSENCMODE="disable", PGCONNECT_TIMEOUT="10")
    return env


def verify_connection(conn, opts):
    row = conn.execute("SELECT current_database(),session_user,inet_server_port(),"
                       "current_setting('server_version_num')::int,ssl FROM pg_stat_ssl "
                       "WHERE pid=pg_backend_pid()").fetchone()
    if not row or row[0] != opts["dbname"] or row[1] != opts["user"] or row[2] != opts["port"] or not row[4]:
        raise BackupError("Database identity or TLS verification failed")
    if not 180000 <= row[3] < 190000:
        raise BackupError("This installation supports PostgreSQL 18 backups")
    return row[3]


def verify_backup_connection(conn, opts):
    version = verify_connection(conn, opts)
    flags = conn.execute(
        "SELECT rolsuper,rolcreatedb,rolcreaterole,rolbypassrls,EXISTS ("
        "SELECT 1 FROM pg_roles privileged WHERE privileged.rolname <> session_user "
        "AND (privileged.rolsuper OR privileged.rolcreatedb OR privileged.rolcreaterole "
        "OR privileged.rolbypassrls OR privileged.rolname IN "
        "('xaciona_owner','xaciona_migrator','xaciona_app','pg_write_all_data',"
        "'pg_execute_server_program','pg_read_server_files','pg_write_server_files')) "
        "AND pg_has_role(session_user,privileged.oid,'MEMBER')) "
        "FROM pg_roles WHERE rolname=session_user"
    ).fetchone()
    if not flags or any(flags):
        raise BackupError("Backup identity must not have administrative privileges")
    return version


def state_files(data):
    data = checked_path(Path(data), directory=True)
    for name in KEYS:
        yield name, checked_path(data / name)
    for name in MARKERS:
        if (data / name).exists() or (data / name).is_symlink():
            yield name, checked_path(data / name)
    for folder in ("files", "uploads_tmp"):
        files = checked_path(data / folder, directory=True)
        for path in sorted(files.rglob("*")):
            info = path.lstat()
            if stat_link(info):
                raise BackupError("Unsafe external state path")
            if path.is_dir():
                continue
            yield folder + "/" + path.relative_to(files).as_posix(), checked_path(path)


def stat_link(info):
    import stat
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def pack_state(data, output, config_files=()):
    entries = list(state_files(data))
    for name, path in config_files:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or name in {".", ".."}:
            raise BackupError("Invalid recovery configuration name")
        entries.append(("configuration/" + name, checked_path(Path(path))))
    if len({name for name, _ in entries}) != len(entries):
        raise BackupError("Duplicate recovery state name")
    index = {}
    with tarfile.open(output, "x") as archive:
        for name, path in entries:
            index[name] = {"bytes": path.stat().st_size, "sha256": sha256(path)}
            archive.add(path, arcname=name, recursive=False)
        import io
        payload = json.dumps(index, sort_keys=True).encode()
        member = tarfile.TarInfo("state-index.json")
        member.size = len(payload)
        archive.addfile(member, io.BytesIO(payload))
    return len(index)


def unpack_state(archive_path, destination):
    """Extract regular, allowlisted members into a new protected directory."""
    destination.mkdir(mode=0o700, exist_ok=False)
    (destination / "files").mkdir()
    (destination / "uploads_tmp").mkdir()
    seen = set()
    with tarfile.open(archive_path, "r:") as archive:
        for member in archive:
            p = PurePosixPath(member.name)
            valid = (member.name in (*KEYS, *MARKERS, "state-index.json") or
                     (len(p.parts) >= 2 and p.parts[0] in {"files", "uploads_tmp", "configuration"}))
            if (not valid or not member.isfile() or p.is_absolute() or ".." in p.parts
                    or "\\" in member.name or ":" in member.name or member.name in seen):
                raise BackupError("Unsafe recovery archive member")
            seen.add(member.name)
            target = destination.joinpath(*p.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            stream = archive.extractfile(member)
            if stream is None:
                raise BackupError("Unreadable recovery archive member")
            with stream, target.open("xb") as out:
                shutil.copyfileobj(stream, out, 1024 * 1024)
    index = read_json(destination / "state-index.json")
    actual = {name: {"bytes": path.stat().st_size, "sha256": sha256(path)}
              for name, path in state_files(destination)}
    cfg = destination / "configuration"
    if cfg.exists():
        for path in cfg.rglob("*"):
            if path.is_file():
                actual[path.relative_to(destination).as_posix()] = {"bytes": path.stat().st_size, "sha256": sha256(path)}
    if actual != index:
        raise BackupError("Restored external state does not match its index")
    return len(index)


def backup(config, *, quiesced=False):
    import psycopg
    root = root_for(config)
    opts = connection_options(config)
    tools = config["tools"]
    for key in ("pg_dump", "pg_restore", "openssl"):
        checked_path(Path(tools[key]))
    recipient = checked_path(Path(config["recipient_certificate"]))
    with exclusive(root):
        stamp = now()
        ident = stamp.strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(8)
        folder = root / ("backup-" + ident)
        folder.mkdir(mode=0o700)
        log(root, "backup_started", id=ident)
        try:
            with tempfile.TemporaryDirectory(prefix=".work-", dir=root) as tmp:
                temp = Path(tmp)
                dump = temp / "database.dump"
                with psycopg.connect(**opts) as conn:
                    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                    version = verify_backup_connection(conn, opts)
                    snapshot = conn.execute("SELECT pg_export_snapshot()").fetchone()[0]
                    role = config.get("dump_role")
                    if role and not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
                        raise BackupError("Invalid dump role")
                    role_args = ["--role", role] if role else []
                    run_tool([tools["pg_dump"], "--format=custom", "--no-password", *role_args,
                              "--snapshot", snapshot, "--file", str(dump)], env=tool_env(opts))
                run_tool([tools["pg_restore"], "--list", str(dump)])
                cms_encrypt(Path(tools["openssl"]), dump, folder / "database.cms", recipient)
                count = None
                if config.get("application_data"):
                    state = temp / "state.tar"
                    count = pack_state(config["application_data"], state, config.get("configuration_files", {}).items())
                    cms_encrypt(Path(tools["openssl"]), state, folder / "state.cms", recipient)
                artifacts = {p.name: {"bytes": p.stat().st_size, "sha256": sha256(p)}
                             for p in folder.iterdir()}
                manifest = {"version": 1, "id": ident, "created_at": stamp.isoformat(), "status": "completed",
                            "database": opts["dbname"], "server_version_num": version,
                            "external_state_entries": count, "external_state_quiesced_attestation": bool(quiesced),
                            "protected": False, "artifacts": artifacts}
                write_json(folder / "manifest.json", manifest)
            log(root, "backup_completed", id=ident)
            return {"status": "completed", "id": ident, "external_state": count is not None,
                    "quiesced_attestation": bool(quiesced)}
        except Exception as exc:
            log(root, "backup_failed", id=ident, error_type=type(exc).__name__)
            # Preserve encrypted artifacts and failure evidence for investigation.
            write_json(folder / "failure.json", {"status": "failed", "id": ident, "error_type": type(exc).__name__})
            raise BackupError("Backup failed; inspect protected status records") from None


def inventory(config, *, verify=True):
    root = root_for(config)
    result = []
    for folder in sorted(root.glob("backup-*")):
        checked_path(folder, directory=True)
        ident = folder.name.removeprefix("backup-")
        if not ID.fullmatch(ident):
            raise BackupError("Unrecognized backup directory")
        if not (folder / "manifest.json").exists():
            result.append({"id": ident, "status": "incomplete", "protected": True})
            continue
        manifest = read_json(folder / "manifest.json")
        if manifest.get("id") != ident or manifest.get("version") != 1 or manifest.get("status") != "completed":
            raise BackupError("Invalid backup manifest")
        valid = True
        artifacts = manifest.get("artifacts", {})
        if "database.cms" not in artifacts or not set(artifacts) <= {"database.cms", "state.cms"}:
            raise BackupError("Invalid backup artifact list")
        if verify:
            for name, entry in artifacts.items():
                path = checked_path(folder / name)
                valid &= path.stat().st_size == entry["bytes"] and sha256(path) == entry["sha256"]
        result.append({"id": ident, "created_at": manifest["created_at"], "status": "verified" if verify and valid
                       else "invalid" if verify else "unverified", "protected": bool(manifest.get("protected")),
                       "external_state": "state.cms" in artifacts,
                       "quiesced": bool(manifest.get("external_state_quiesced_attestation"))})
    return result


def retention(config):
    root = root_for(config)
    entries = inventory(config)
    policy = config.get("retention")
    keep = set()
    valid = (isinstance(policy, dict) and bool(policy.get("approval_reference"))
             and all(type(policy.get(k)) is int and policy[k] >= 0 for k in ("daily", "weekly", "monthly"))
             and any(policy[k] > 0 for k in ("daily", "weekly", "monthly"))
             and isinstance(policy.get("legal_holds"), list)
             and all(isinstance(i, str) and ID.fullmatch(i) for i in policy["legal_holds"])
             and isinstance(policy.get("protected_backup_ids", []), list)
             and all(isinstance(i, str) and ID.fullmatch(i) for i in policy.get("protected_backup_ids", [])))
    if not valid or any(e["status"] != "verified" for e in entries):
        result = {"status": "preserve_all", "eligible": [], "preserved": [e["id"] for e in entries]}
    else:
        keep.update(policy["legal_holds"])
        keep.update(policy.get("protected_backup_ids", []))
        keep.update(e["id"] for e in entries if e["protected"])
        ordered = sorted(entries, key=lambda e: e["created_at"], reverse=True)
        for kind, fmt in (("daily", "%Y-%m-%d"), ("weekly", "%G-%V"), ("monthly", "%Y-%m")):
            buckets = set()
            for entry in ordered:
                stamp = datetime.fromisoformat(entry["created_at"])
                bucket = stamp.astimezone(timezone.utc).strftime(fmt)
                if bucket not in buckets and len(buckets) < policy[kind]:
                    buckets.add(bucket)
                    keep.add(entry["id"])
        result = {"status": "evaluated", "eligible": sorted(e["id"] for e in entries if e["id"] not in keep),
                  "preserved": sorted(e["id"] for e in entries if e["id"] in keep)}
    log(root, "retention_evaluated", status=result["status"], eligible_count=len(result["eligible"]),
        preserved_count=len(result["preserved"]))
    return result


def scheduled(config, *, quiesced=False):
    interval = config.get("schedule", {}).get("interval_seconds")
    if type(interval) is not int or interval < 1 or not config.get("schedule", {}).get("approval_reference"):
        raise BackupError("An approved backup schedule is required")
    entries = inventory(config)
    verified = [e for e in entries if e["status"] == "verified"]
    if verified and (now() - max(datetime.fromisoformat(e["created_at"]) for e in verified)).total_seconds() < interval:
        return {"status": "not_due"}
    return backup(config, quiesced=quiesced)


def monitor(config):
    """Evaluate local evidence and optional PostgreSQL archive status without sending alerts."""
    import shutil
    import psycopg

    root = root_for(config)
    entries = inventory(config)
    verified = [e for e in entries if e["status"] == "verified"]
    age_limit = config.get("monitoring", {}).get("max_backup_age_seconds")
    free_limit = config.get("monitoring", {}).get("min_free_bytes")
    checks = {"integrity": "passed" if entries and len(verified) == len(entries) else "failed"}
    age = ((now() - max(datetime.fromisoformat(e["created_at"]) for e in verified)).total_seconds()
           if verified else None)
    free = shutil.disk_usage(root).free
    checks["backup_age"] = ("unconfigured" if type(age_limit) is not int or age_limit < 1 else
                            "passed" if age is not None and 0 <= age <= age_limit else "failed")
    checks["capacity"] = ("unconfigured" if type(free_limit) is not int or free_limit < 0 else
                          "passed" if free >= free_limit else "failed")
    recovery_limit = config.get("monitoring", {}).get("max_recovery_age_seconds")
    if recovery_limit is not None:
        if type(recovery_limit) is not int or recovery_limit < 1:
            checks["recovery_age"] = "unconfigured"
        else:
            latest = None
            events = root / "events.jsonl"
            if events.exists():
                for line in checked_path(events).read_text(encoding="utf-8").splitlines():
                    event = json.loads(line)
                    if event.get("event") == "recovery_verified" and event.get("status") == "runtime_verified":
                        latest = datetime.fromisoformat(event["time"])
            elapsed = (now() - latest).total_seconds() if latest else None
            checks["recovery_age"] = "passed" if elapsed is not None and 0 <= elapsed <= recovery_limit else "failed"
    if config.get("monitor_archive") is True:
        opts = connection_options(config)
        with psycopg.connect(**opts) as conn:
            verify_backup_connection(conn, opts)
            mode, archived, failed = conn.execute(
                "SELECT current_setting('archive_mode'),last_archived_time,last_failed_time "
                "FROM pg_stat_archiver").fetchone()
        checks["archive"] = ("failed" if mode == "off" or (failed and (not archived or failed > archived))
                             else "passed" if archived else "unverified")
    result = {"status": "critical" if "failed" in checks.values() else
              "unverified" if any(v in {"unconfigured", "unverified"} for v in checks.values()) else "passed",
              "checks": checks, "latest_backup_age_seconds": age, "free_bytes": free}
    log(root, "monitor_evaluated", status=result["status"], checks=checks)
    return result


def dispatch_monitor(config, result):
    """Send only on explicit invocation with an approved receiver reference."""
    if result["status"] != "critical":
        return {"status": "not_required"}
    if not config.get("monitoring", {}).get("receiver_approval_reference"):
        raise BackupError("Approved backup alert receiver is required")
    url = os.environ.get("XACIONA_BACKUP_ALERT_URL")
    if not url:
        raise BackupError("Approved backup alert receiver is missing")
    from scripts.database.pg94_alert_dispatch import _post_json
    _post_json(url, {"event": "xaciona_backup_monitor", "checks": result["checks"]}, timeout_seconds=10)
    log(root_for(config), "monitor_alert_delivered")
    return {"status": "delivered"}


def restore(config, ident, destination, *, key):
    root = root_for(config)
    log(root, "restore_started", id=ident if ID.fullmatch(ident) else "invalid")
    try:
        return _restore(config, ident, destination, key=key)
    except Exception as exc:
        log(root, "restore_failed", error_type=type(exc).__name__)
        raise


def _restore(config, ident, destination, *, key):
    """Restore to a pre-provisioned, empty, explicitly named disposable database."""
    import psycopg
    if not ID.fullmatch(ident):
        raise BackupError("Invalid backup identity")
    root = root_for(config)
    entry = next((e for e in inventory(config) if e["id"] == ident), None)
    if not entry or entry["status"] != "verified" or not entry["external_state"] or not entry["quiesced"]:
        raise BackupError("Complete, verified and quiesced backup required for application recovery")
    target = config.get("restore_connection")
    if not target or not re.fullmatch(r"xaciona_pg11_restore_[a-f0-9]{12}_test", target.get("database", "")):
        raise BackupError("Explicit disposable restore identity required")
    if target["database"] == config["connection"]["database"]:
        raise BackupError("Restore target must differ from source")
    opts = connection_options({"connection": target}, "XACIONA_BACKUP_RESTORE_PASSWORD")
    if destination.exists() or destination.is_symlink():
        raise BackupError("Recovery directory must be new")
    protected_directory(destination.parent, config.get("allowed_sids", ()))
    folder = root / ("backup-" + ident)
    tools = config["tools"]
    recipient = Path(config["recipient_certificate"])
    protected_file(Path(key), config.get("allowed_sids", ()))
    with tempfile.TemporaryDirectory(prefix=".restore-", dir=root) as tmp:
        temp = Path(tmp)
        dump, state = temp / "database.dump", temp / "state.tar"
        cms_decrypt(Path(tools["openssl"]), folder / "database.cms", dump, recipient, Path(key))
        cms_decrypt(Path(tools["openssl"]), folder / "state.cms", state, recipient, Path(key))
        run_tool([tools["pg_restore"], "--list", str(dump)])
        with psycopg.connect(**opts) as conn:
            verify_connection(conn, opts)
            expected_system = target.get("system_identifier")
            actual_system = str(conn.execute("SELECT system_identifier FROM pg_control_system()").fetchone()[0])
            if not expected_system or actual_system != str(expected_system):
                raise BackupError("Restore cluster identity mismatch")
            count = conn.execute("SELECT count(*) FROM pg_namespace WHERE nspname NOT LIKE 'pg_%' "
                                 "AND nspname NOT IN ('public','information_schema')").fetchone()[0]
            public = conn.execute("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                                  "WHERE n.nspname='public'").fetchone()[0]
            if count or public:
                raise BackupError("Restore database must be empty")
        # Preserve ownership and ACLs. The configured restore role must be
        # authorized to restore the original owners and grants.
        run_tool([tools["pg_restore"], "--exit-on-error", "--single-transaction", "--no-password",
                  "--dbname", opts["dbname"], str(dump)], env=tool_env(opts))
        entries = unpack_state(state, destination)
    log(root, "restore_completed", id=ident, external_state_entries=entries)
    return {"status": "restored_pending_application_verification", "id": ident, "external_state_entries": entries}


def verify_recovery(config, destination, *, runtime=False):
    root = root_for(config)
    try:
        return _verify_recovery(config, destination, runtime=runtime)
    except Exception as exc:
        log(root, "recovery_verification_failed", runtime=bool(runtime), error_type=type(exc).__name__)
        raise


def _verify_recovery(config, destination, *, runtime=False):
    """Reuse the PG-7 verifier in a clean child bound to the disposable restore."""
    import psycopg
    target = config.get("restore_connection", {})
    if not re.fullmatch(r"xaciona_pg11_restore_[a-f0-9]{12}_test", target.get("database", "")):
        raise BackupError("Explicit disposable restore identity required")
    verify_opts = connection_options({"connection": config["verification_connection"]},
                                     "XACIONA_BACKUP_VERIFY_PASSWORD")
    if verify_opts["dbname"] != target["database"] or verify_opts["user"] != "xaciona_migrator":
        raise BackupError("Verification identity does not match restore")
    with psycopg.connect(**verify_opts) as conn:
        verify_connection(conn, verify_opts)
        actual = str(conn.execute("SELECT system_identifier FROM pg_control_system()").fetchone()[0])
        if actual != str(target.get("system_identifier")):
            raise BackupError("Verification cluster identity mismatch")
    checked_path(destination, directory=True)
    env = {k: v for k, v in os.environ.items() if k.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP"}}
    env.update(XACIONA_DB_BACKEND="postgresql", XACIONA_DB_HOST=verify_opts["host"],
               XACIONA_DB_PORT=str(verify_opts["port"]), XACIONA_DB_NAME=verify_opts["dbname"],
               XACIONA_DB_USER=verify_opts["user"], XACIONA_DB_PASSWORD=verify_opts["password"],
               XACIONA_DB_SSL_MODE="verify-full", XACIONA_DB_SSL_ROOT_CERT=verify_opts["sslrootcert"],
               XACIONA_DATA=str(destination.resolve()), XACIONA_DISABLE_BACKGROUND_MAINTENANCE="true",
               XACIONA_ALLOWED_HOSTS="localhost,127.0.0.1,testserver")
    if runtime:
        app = connection_options({"connection": config["runtime_connection"]},
                                 "XACIONA_BACKUP_RUNTIME_PASSWORD")
        if app["dbname"] != target["database"] or app["user"] != "xaciona_app":
            raise BackupError("Runtime identity does not match restore")
        probe = config.get("runtime_probe", {})
        if not all(re.fullmatch(r"pg95_user_[0-9]+", probe.get(k, "")) for k in ("first", "second")):
            raise BackupError("Runtime requires explicitly provisioned synthetic accounts")
        password = os.environ.get("XACIONA_BACKUP_PROBE_PASSWORD")
        if not password:
            raise BackupError("Synthetic probe password is missing")
        env.update(XACIONA_DB_USER=app["user"], XACIONA_DB_PASSWORD=app["password"],
                   XACIONA_PG11_PROBE_FIRST=probe["first"], XACIONA_PG11_PROBE_SECOND=probe["second"],
                   XACIONA_PG11_PROBE_PASSWORD=password, XACIONA_PG11_PROBE_GROUP=probe["group"])
    root = root_for(config)
    with tempfile.TemporaryDirectory(prefix=".verify-", dir=root) as temp:
        report = Path(temp) / "result.json"
        env["XACIONA_PG11_REPORT"] = str(report)
        env["XACIONA_PG11_RUNTIME"] = "1" if runtime else "0"
        try:
            run_tool([sys.executable, "-m", "scripts.database.pg11_recovery_probe"], env=env)
        except BackupError:
            if report.is_file():
                raise RecoveryProbeError(read_json(report)) from None
            raise
        result = read_json(report)
    log(root, "recovery_verified", status=result.get("status"), runtime=bool(runtime))
    return result
