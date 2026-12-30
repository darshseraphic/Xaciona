"""Manage encrypted PostgreSQL backups. Retention evaluation never deletes files."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

from tools.database_backup import manager
from tools.database_backup.storage import BackupError, checked_path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("backup", "scheduled"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--state-quiesced", action="store_true",
                         help="Attest external state was quiesced across the database snapshot")
    for name in ("inventory", "retention", "physical-backup", "archive-command", "validate-wal"):
        commands.add_parser(name)
    monitor = commands.add_parser("monitor")
    monitor.add_argument("--dispatch-approved", action="store_true")
    loop = commands.add_parser("schedule-loop")
    loop.add_argument("--poll-seconds", type=int, required=True)
    loop.add_argument("--ticks", type=int, required=True, help="Bounded number of scheduler checks")
    loop.add_argument("--state-quiesced", action="store_true")
    physical = commands.add_parser("prepare-recovery")
    for name in ("base-id", "target-name"):
        physical.add_argument("--" + name, required=True)
    for name in ("destination", "certificate", "key"):
        physical.add_argument("--" + name, type=Path, required=True)
    physical.add_argument("--port", type=int, required=True)
    point = commands.add_parser("verify-recovery-point")
    point.add_argument("--destination", type=Path, required=True)
    point.add_argument("--lsn", required=True)
    restore = commands.add_parser("restore")
    restore.add_argument("--id", required=True)
    restore.add_argument("--destination", type=Path, required=True)
    restore.add_argument("--key", type=Path, required=True)
    restore.add_argument("--confirm-disposable", action="store_true", required=True)
    verify = commands.add_parser("verify-recovery")
    verify.add_argument("--destination", type=Path, required=True)
    verify.add_argument("--runtime", action="store_true",
                        help="Exercise explicitly configured synthetic accounts on the disposable restore")
    args = parser.parse_args(argv)
    try:
        config = json.loads(checked_path(args.config).read_text(encoding="utf-8-sig"))
        if args.command == "backup":
            result = manager.backup(config, quiesced=args.state_quiesced)
        elif args.command == "scheduled":
            result = manager.scheduled(config, quiesced=args.state_quiesced)
        elif args.command == "inventory":
            result = {"backups": manager.inventory(config)}
        elif args.command == "retention":
            result = manager.retention(config)
        elif args.command == "monitor":
            result = manager.monitor(config)
            if args.dispatch_approved:
                result["delivery"] = manager.dispatch_monitor(config, result)
        elif args.command == "schedule-loop":
            if not 1 <= args.poll_seconds <= 86400 or not 1 <= args.ticks <= 100000:
                raise BackupError("Invalid scheduler bounds")
            counts = {}
            for tick in range(args.ticks):
                status = manager.scheduled(config, quiesced=args.state_quiesced)["status"]
                counts[status] = counts.get(status, 0) + 1
                if tick + 1 < args.ticks:
                    time.sleep(args.poll_seconds)
            result = {"status": "completed", "checks": counts}
        elif args.command == "archive-command":
            from tools.database_backup.wal import archive_command
            result = {"command": archive_command(Path(config["wal_archive_directory"]))}
        elif args.command == "validate-wal":
            from tools.database_backup.wal import validate_configuration
            result = validate_configuration(config)
        elif args.command == "prepare-recovery":
            from tools.database_backup.wal import prepare_recovery
            result = prepare_recovery(config, args.base_id, args.destination, args.target_name,
                                      args.port, args.certificate, args.key)
        elif args.command == "verify-recovery-point":
            import psycopg
            from tools.database_backup.wal import recovery_point_status
            target = config["recovery_point_connection"]
            if (target.get("host") != "127.0.0.1" or not target.get("disposable_attested")
                    or not str(target.get("system_identifier", "")).isdecimal()):
                raise BackupError("Explicit isolated recovery connection required")
            opts = manager.connection_options({"connection": target}, "XACIONA_BACKUP_RESTORE_PASSWORD")
            with psycopg.connect(**opts) as conn:
                manager.verify_connection(conn, opts)
                actual = str(conn.execute("SELECT system_identifier FROM pg_control_system()").fetchone()[0])
                if actual != target["system_identifier"]:
                    raise BackupError("Recovery cluster identity mismatch")
                result = recovery_point_status(conn, args.destination, args.lsn)
        elif args.command == "physical-backup":
            from tools.database_backup.wal import physical_backup
            result = physical_backup(config)
        elif args.command == "verify-recovery":
            result = manager.verify_recovery(config, args.destination, runtime=args.runtime)
        else:
            result = manager.restore(config, args.id, args.destination, key=args.key)
    except Exception as exc:
        result = {"status": "blocked", "error_type": type(exc).__name__}
        if isinstance(exc, BackupError):
            result["reason"] = str(exc)
    print(json.dumps(result, sort_keys=True))
    return 1 if result.get("status") in {"blocked", "critical"} else 0


if __name__ == "__main__":
    raise SystemExit(main())
