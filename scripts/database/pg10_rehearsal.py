"""Prepare and verify a disposable migration without selecting an application DB.

This command never writes to PostgreSQL. See docs/PG10-MIGRATION-REHEARSAL.md.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.database_migration.pg10_rehearsal import (  # noqa: E402
    RehearsalError, connect_target, create_snapshot, inspect_target, inventory_custom_backup,
    migrate_storage_setting, open_source, prepare_snapshot, reconcile,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("snapshot", "prepare"):
        snapshot = commands.add_parser(name)
        snapshot.add_argument("--source", required=True, type=Path)
        snapshot.add_argument("--source-kind", required=True, choices=("synthetic", "authorized-copy"))
        snapshot.add_argument("--destination", required=True, type=Path)
    for name in ("preflight", "reconcile", "migrate-setting"):
        command = commands.add_parser(name)
        command.add_argument("--host", required=True)
        command.add_argument("--port", required=True, type=int)
        command.add_argument("--database", required=True)
        command.add_argument("--ca-file", required=True)
        if name == "reconcile":
            command.add_argument("--snapshot", required=True, type=Path)
            command.add_argument("--session-cutoff", required=True, type=int)
        if name == "migrate-setting":
            command.add_argument("--snapshot", required=True, type=Path)
            command.add_argument("--apply", required=True, action="store_true")
    backup = commands.add_parser("backup-inventory")
    backup.add_argument("--backup", required=True, type=Path)
    backup.add_argument("--expected-sha256")
    for command in commands.choices.values():
        command.add_argument("--report", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        # Reserve the report before performing work. Never overwrite prior evidence.
        with args.report.open("x", encoding="utf-8") as report:
            try:
                if args.command in ("snapshot", "prepare"):
                    operation = create_snapshot if args.command == "snapshot" else prepare_snapshot
                    result = operation(args.source, args.destination)
                    result["source_kind"] = args.source_kind
                elif args.command == "backup-inventory":
                    result = inventory_custom_backup(args.backup, args.expected_sha256)
                elif args.command == "migrate-setting":
                    with closing(open_source(args.snapshot)) as source, closing(connect_target(
                        args.host, args.port, args.database, os.environ.get("XACIONA_REHEARSAL_PASSWORD", ""),
                        args.ca_file, writable=True)) as target:
                        try:
                            result = migrate_storage_setting(source, target, args.host, args.port, args.database)
                            target.commit()
                        except BaseException:
                            target.rollback()
                            raise
                else:
                    with closing(connect_target(args.host, args.port, args.database,
                                                os.environ.get("XACIONA_REHEARSAL_PASSWORD", ""), args.ca_file)) as target:
                        result = inspect_target(target, args.host, args.port, args.database,
                                                require_empty=args.command == "preflight")
                        if args.command == "reconcile" and result["status"] == "passed":
                            with closing(open_source(args.snapshot)) as source:
                                result["reconciliation"] = reconcile(source, target, session_cutoff=args.session_cutoff)
                            result["status"] = result["reconciliation"]["status"]
                result["production_cutover_authorized"] = False
            except Exception as exc:
                # Driver exceptions can contain connection strings or other sensitive values.
                result = {"status": "blocked", "error": str(exc) if isinstance(exc, RehearsalError)
                          else "Rehearsal operation failed; inspect local configuration and input safely.",
                          "production_cutover_authorized": False}
            json.dump(result, report, indent=2, sort_keys=True)
            report.write("\n")
    except OSError:
        print("The report must be a new writable file.", file=sys.stderr)
        return 2
    print("Rehearsal check " + result["status"] + ".")
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
