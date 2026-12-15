"""PG-4.3–PG-4.6 combined account-state migration CLI."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
_PROJECT_ROOT_TEXT = str(PROJECT_ROOT)
if _PROJECT_ROOT_TEXT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT_TEXT)

from tools.database_migration.pg4_account_state import (  # noqa: E402
    AccountStateMigrationError,
    run_account_state_migration,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "PG-4.3–PG-4.6: migrate join requests, account preferences, privacy "
            "exceptions, valid sessions and valid login challenges in one transaction."
        )
    )
    parser.add_argument("--sqlite-path", type=Path, required=True)
    parser.add_argument("--totp-key", type=Path)
    parser.add_argument("--preflight-report", type=Path, required=True)
    parser.add_argument("--user-migration-report", type=Path, required=True)
    parser.add_argument("--state-migration-report", type=Path, help="Previous successful PG-4.3–PG-4.6 apply report; required for verify-only.")
    parser.add_argument("--report", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--verify-only", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = run_account_state_migration(
            sqlite_path=args.sqlite_path,
            totp_key_path=args.totp_key,
            preflight_report_path=args.preflight_report,
            user_migration_report_path=args.user_migration_report,
            report_path=args.report,
            state_migration_report_path=args.state_migration_report,
            apply=args.apply,
            verify_only=args.verify_only,
        )
        # Report is created atomically by the module after a completed run.
        from tools.database_migration.pg4_account_state import _write_report
        _write_report(args.report, report)
        print(json.dumps(report, indent=2, sort_keys=True))
        print(f"Report: {args.report.expanduser().absolute()}")
        return 0 if report["status"] in {"passed", "ready_for_apply"} else 2
    except AccountStateMigrationError as exc:
        print(f"PG-4.3–PG-4.6 blocked: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
