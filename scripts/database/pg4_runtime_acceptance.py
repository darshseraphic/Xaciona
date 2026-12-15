"""PG-4.6 runtime acceptance CLI (requires xaciona_app + migrator process secrets)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
_PROJECT_ROOT_TEXT = str(PROJECT_ROOT)
if _PROJECT_ROOT_TEXT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT_TEXT)

from tools.database_migration.pg4_runtime_acceptance import (  # noqa: E402
    RuntimeAcceptanceError,
    run_and_write,
)


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: pg4_runtime_acceptance.py <new-report-path>", file=sys.stderr)
        return 2
    try:
        report = run_and_write(Path(sys.argv[1]))
        print(json.dumps(report, indent=2, sort_keys=True))
        print(f"Report: {Path(sys.argv[1]).expanduser().absolute()}")
        return 0 if report.get("status") == "passed" else 2
    except RuntimeAcceptanceError as exc:
        print(f"PG-4.6 runtime acceptance blocked: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"PG-4.6 runtime acceptance failed ({type(exc).__name__}).", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
