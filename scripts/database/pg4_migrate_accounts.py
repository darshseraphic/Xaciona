"""PG-4.2 CLI for core user/account credential migration.

This script is also invoked by absolute path from the Windows PowerShell
runner. Python then places scripts/database (not the repository root) at
sys.path[0]. Add the repository root before importing the project's ``tools``
and ``app`` packages so invocation works independently of the caller's
working directory.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
_PROJECT_ROOT_TEXT = str(PROJECT_ROOT)
if _PROJECT_ROOT_TEXT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT_TEXT)

from tools.database_migration.pg4_accounts import (  # noqa: E402
    MigrationError,
    run_pg42_migration,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "PG-4.2: migrate XACIONA users and authentication credentials "
            "to an isolated PostgreSQL target."
        )
    )
    parser.add_argument(
        "--sqlite-path",
        type=Path,
        required=True,
        help="Read-only SQLite source database.",
    )
    parser.add_argument(
        "--totp-key",
        type=Path,
        help="Existing TOTP key; required only if source TOTP values exist.",
    )
    parser.add_argument(
        "--preflight-report",
        type=Path,
        required=True,
        help="Accepted PG-4.1 JSON report for this source and target.",
    )
    parser.add_argument(
        "--report",
        type=Path,
        required=True,
        help="New local path for sanitized PG-4.2 JSON report.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--apply",
        action="store_true",
        help="Perform the atomic import. Default is dry-run.",
    )
    mode.add_argument(
        "--verify-only",
        action="store_true",
        help="Compare an already imported target without writing.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = run_pg42_migration(
            sqlite_path=args.sqlite_path,
            totp_key_path=args.totp_key,
            preflight_report_path=args.preflight_report,
            report_path=args.report,
            apply=args.apply,
            verify_only=args.verify_only,
        )
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report["status"] in {"passed", "ready_for_apply"} else 2
    except MigrationError as exc:
        print(f"PG-4.2 blocked: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
