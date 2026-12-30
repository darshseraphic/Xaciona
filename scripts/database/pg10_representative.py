"""Protected offline intake and read-only reconciliation for WP-6.

No command opens the configured live SQLite database or applies migrations.
See docs/PG10-REPRESENTATIVE-DATA-REHEARSAL.md for the operator procedure.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.database_migration import pg10_representative_intake as intake  # noqa: E402


def configured_source() -> dict:
    """Resolve process configuration without opening or statting the database."""
    for name in ("XACIONACHAT_DATA", "XACIONA_DATA", "OFFICECHAT_DATA"):
        value = os.environ.get(name, "").strip()
        if value:
            break
    else:
        name, value = "application-default", "data"
    return {"configuration_source": name, "candidate": os.path.abspath(os.path.expanduser(value)) + os.sep + "officechat.db",
            "database_opened": False, "service_configuration_verified": False}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("config", help="Resolve the current process's candidate path without opening it")
    for name in ("capture-quiesced", "verify-capture", "snapshot", "validate", "prepare-migration-copy", "target-preflight", "reconcile", "recovery-inventory"):
        command = commands.add_parser(name)
        command.add_argument("--protected-root", type=Path, required=True)
        command.add_argument("--authorization", type=Path, required=True)
        command.add_argument("--output", type=Path, required=True)
        if name == "reconcile":
            command.add_argument("--pg4-report", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "config":
            result = configured_source()
        else:
            operation = {"capture-quiesced": intake.capture_quiesced, "verify-capture": intake.verify_capture,
                         "snapshot": intake.snapshot, "validate": intake.validate,
                         "prepare-migration-copy": intake.prepare_migration_copy,
                         "target-preflight": intake.target_preflight,
                         "reconcile": intake.reconcile_target,
                         "recovery-inventory": intake.recovery_inventory}[args.command]
            arguments = [args.authorization, args.protected_root, args.output]
            if args.command == "reconcile":
                arguments.append(args.pg4_report)
            result = operation(*arguments)
    except intake.IntakeError as exc:
        result = {"status": "blocked", "reason": str(exc)}
    except Exception:
        # Filesystem, SQLite and driver exceptions may contain sensitive paths or values.
        result = {"status": "blocked", "reason": "operation_failed"}
    print(json.dumps(result, sort_keys=True))
    return 0 if args.command == "config" or result.get("status") in {"passed", "ready_for_owner_review", "inventory_only"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
