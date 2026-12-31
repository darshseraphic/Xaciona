"""WAL archive and isolated point-in-time recovery preparation."""
from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from .storage import BackupError, checked_path, protected_directory, run_tool, sha256

WAL_NAME = re.compile(r"(?:[0-9A-F]{24}(?:\.[0-9A-F]{8}\.backup|\.partial)?|[0-9A-F]{8}\.history)\Z")
RECOVERY_LIMITS = ("max_connections", "max_worker_processes", "max_wal_senders",
                   "max_prepared_transactions", "max_locks_per_transaction")


def archive_file(source: Path, name: str, root: Path):
    if not WAL_NAME.fullmatch(name):
        raise BackupError("Invalid WAL archive name")
    root = protected_directory(root)
    source = checked_path(source)
    target = root / name
    if target.exists() or target.is_symlink():
        if sha256(target) != sha256(source):
            raise BackupError("Existing WAL archive differs")
        return
    fd, temp_name = tempfile.mkstemp(prefix=".wal-", dir=root)
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as out, source.open("rb") as stream:
            shutil.copyfileobj(stream, out, 1024 * 1024)
            out.flush()
            os.fsync(out.fileno())
        if sha256(temp) != sha256(source):
            raise BackupError("WAL copy checksum mismatch")
        try:
            if os.name == "nt":
                os.rename(temp, target)  # Windows rename refuses an existing destination.
            else:
                os.link(temp, target)  # Atomic no-overwrite publication.
        except FileExistsError:
            if sha256(target) != sha256(temp):
                raise BackupError("Concurrent WAL archive differs") from None
    finally:
        temp.unlink(missing_ok=True)


def fetch_file(name: str, archive: Path, target: Path, data_directory: Path):
    if not WAL_NAME.fullmatch(name):
        raise BackupError("Invalid WAL restore name")
    archive = protected_directory(archive)
    source = checked_path(archive / name)
    root = checked_path(data_directory, directory=True)
    marker = checked_path(root / ".xaciona-pg11-recovery")
    if marker.read_text(encoding="utf-8") != "isolated-recovery-v1\n":
        raise BackupError("Isolated recovery marker required")
    target = Path(os.path.abspath(target if target.is_absolute() else root / target))
    wal_dir = checked_path(root / "pg_wal", directory=True)
    if target.parent != wal_dir or target.name not in {"RECOVERYXLOG", "RECOVERYHISTORY"}:
        raise BackupError("Restore destination must be a PostgreSQL WAL recovery path")
    if target.exists() or target.is_symlink():
        checked_path(target)
    fd, temp_name = tempfile.mkstemp(prefix=".restore-", dir=wal_dir)
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as out, source.open("rb") as stream:
            shutil.copyfileobj(stream, out, 1024 * 1024)
            out.flush()
            os.fsync(out.fileno())
        if sha256(temp) != sha256(source):
            raise BackupError("WAL restore checksum mismatch")
        os.replace(temp, target)  # Only PostgreSQL's validated recovery scratch path.
    finally:
        temp.unlink(missing_ok=True)


def shell_arg(value):
    value = str(value)
    if any(c in value for c in '%"!\r\n&|<>^'):
        raise BackupError("Unsafe archive command path")
    if os.name == "nt":
        return '"' + value + '"'
    import shlex
    return shlex.quote(value)


def archive_command(root):
    root = protected_directory(root)
    script = Path(__file__).resolve().parents[2] / "scripts/database/pg11_wal.py"
    return " ".join((shell_arg(sys.executable), shell_arg(script), "archive",
                     "--root", shell_arg(root), "--source", '"%p"', "--name", '"%f"'))


def validate_configuration(config):
    """Check the live archive contract without exposing its command or changing it."""
    import psycopg
    from .manager import connection_options, verify_backup_connection
    archive = protected_directory(Path(config["wal_archive_directory"]), config.get("allowed_sids", ()))
    expected = archive_command(archive)
    opts = connection_options(config)
    with psycopg.connect(**opts) as conn:
        verify_backup_connection(conn, opts)
        mode, level, command, archived, failed = conn.execute(
            "SELECT current_setting('archive_mode'),current_setting('wal_level'),"
            "current_setting('archive_command'),last_archived_time,last_failed_time FROM pg_stat_archiver"
        ).fetchone()
    checks = {"archive_enabled": mode in {"on", "always"}, "wal_level_sufficient": level in {"replica", "logical"},
              "command_matches": command == expected, "last_archive_succeeded": bool(archived),
              "latest_failure_resolved": not failed or bool(archived and archived >= failed),
              "destination_protected": True}
    return {"status": "passed" if all(checks.values()) else "critical", "checks": checks}


def recovery_configuration(*, archive, data_directory, target_name, port, certificate, key, server_limits):
    """Return isolated-clone settings. This never edits a running server."""
    archive = protected_directory(Path(archive))
    data_directory = checked_path(Path(data_directory), directory=True)
    certificate, key = checked_path(Path(certificate)), checked_path(Path(key))
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,63}", target_name) or type(port) is not int or not 1024 <= port <= 65535:
        raise BackupError("Invalid recovery target or port")
    if (not isinstance(server_limits, dict) or set(server_limits) != set(RECOVERY_LIMITS)
            or any(type(v) is not int or v < 0 or v > 2147483647 for v in server_limits.values())):
        raise BackupError("Verified primary recovery limits are required")
    script = Path(__file__).resolve().parents[2] / "scripts/database/pg11_wal.py"
    command = " ".join((shell_arg(sys.executable), shell_arg(script), "fetch", "--root", shell_arg(archive),
                        "--data-directory", shell_arg(data_directory), "--name", '"%f"', "--target", '"%p"'))
    def literal(s):
        return "'" + str(s).replace("\\", "\\\\").replace("'", "''") + "'"
    return "\n".join(("listen_addresses = '127.0.0.1'", f"port = {port}", "ssl = on",
        f"ssl_cert_file = {literal(certificate)}", f"ssl_key_file = {literal(key)}",
        "archive_mode = off", f"restore_command = {literal(command)}",
        f"recovery_target_name = {literal(target_name)}", "recovery_target_action = 'pause'",
        *(f"{name} = {server_limits[name]}" for name in RECOVERY_LIMITS), ""))


def physical_backup(config):
    """Create and verify a protected physical base backup for PITR."""
    from .manager import root_for, connection_options, tool_env, verify_backup_connection, now, write_json, log
    import psycopg
    if not config.get("physical_storage_encryption_approval"):
        raise BackupError("Physical backups require approved encrypted storage")
    root = root_for(config)
    opts = connection_options(config)
    tools = config["tools"]
    for name in ("pg_basebackup", "pg_verifybackup"):
        checked_path(Path(tools[name]))
    with psycopg.connect(**opts) as conn:
        verify_backup_connection(conn, opts)
        limits = {name: int(value) for name, value in conn.execute(
            "SELECT name,setting FROM pg_settings WHERE name=ANY(%s)", (list(RECOVERY_LIMITS),))}
        if set(limits) != set(RECOVERY_LIMITS):
            raise BackupError("Primary recovery limits could not be verified")
    folder = root / ("base-" + now().strftime("%Y%m%dT%H%M%SZ") + "-" + os.urandom(8).hex())
    folder.mkdir(mode=0o700)
    try:
        run_tool([tools["pg_basebackup"], "--no-password", "--format=plain", "--wal-method=stream",
                  "--checkpoint=fast", "--manifest-checksums=SHA256", "--pgdata", str(folder / "data")],
                 env=tool_env(opts))
        run_tool([tools["pg_verifybackup"], str(folder / "data")])
        write_json(folder / "status.json", {"status": "verified", "database": opts["dbname"],
                                         "created_at": now().isoformat(), "server_limits": limits})
        log(root, "physical_backup_verified")
    except Exception:
        log(root, "physical_backup_failed")
        raise BackupError("Physical backup failed; preserved for investigation") from None
    return {"status": "verified", "base_backup": folder.name}


def prepare_recovery(config, base_id, destination, target_name, port, certificate, key):
    """Copy a verified base backup into a new isolated recovery directory."""
    from .manager import root_for, read_json
    if not re.fullmatch(r"base-[0-9]{8}T[0-9]{6}Z-[a-f0-9]{16}", base_id):
        raise BackupError("Invalid base backup identity")
    root = root_for(config)
    base = checked_path(root / base_id / "data", directory=True)
    status = read_json(root / base_id / "status.json")
    if status.get("status") != "verified":
        raise BackupError("Base backup was not verified")
    protected_directory(destination.parent, config.get("allowed_sids", ()))
    if destination.exists() or destination.is_symlink():
        raise BackupError("Recovery directory must be new")
    for path in base.rglob("*"):
        info = path.lstat()
        if __import__("stat").S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise BackupError("Tablespace links and reparse points require separate recovery")
    run_tool([config["tools"]["pg_verifybackup"], str(base)])
    archive = Path(config["wal_archive_directory"])
    settings = recovery_configuration(archive=archive, data_directory=destination.parent, target_name=target_name,
                                      port=port, certificate=certificate, key=key, server_limits=status.get("server_limits"))
    shutil.copytree(base, destination)
    # Regenerate all server settings, avoiding inherited paths and commands.
    settings = recovery_configuration(archive=archive, data_directory=destination, target_name=target_name,
                                      port=port, certificate=certificate, key=key, server_limits=status.get("server_limits"))
    (destination / "postgresql.conf").write_text(settings, encoding="utf-8")
    (destination / "postgresql.auto.conf").write_text("", encoding="utf-8")
    (destination / "pg_hba.conf").write_text(
        "hostssl all all 127.0.0.1/32 scram-sha-256\nhost all all 0.0.0.0/0 reject\n",
        encoding="utf-8")
    if (destination / "standby.signal").exists():
        raise BackupError("Unexpected standby configuration in base backup")
    (destination / "recovery.signal").touch(exist_ok=False)
    (destination / ".xaciona-pg11-recovery").write_text("isolated-recovery-v1\n", encoding="utf-8")
    return {"status": "prepared", "target_name": target_name, "port": port,
            "startup_performed": False}


def recovery_point_status(connection, expected_directory, expected_lsn):
    """Check a paused isolated recovery against its recorded restore-point LSN."""
    if not re.fullmatch(r"[0-9A-F]+/[0-9A-F]+", expected_lsn):
        raise BackupError("Invalid recovery-point LSN")
    row = connection.execute(
        "SELECT current_setting('data_directory'),pg_is_in_recovery(),pg_is_wal_replay_paused(),"
        "pg_last_wal_replay_lsn() >= %s::pg_lsn", (expected_lsn,)).fetchone()
    if not row or Path(row[0]).resolve() != Path(expected_directory).resolve() or not all(row[1:]):
        raise BackupError("Recovery has not paused at the expected isolated target")
    return {"status": "paused_at_or_after_recorded_lsn", "verified": True}
