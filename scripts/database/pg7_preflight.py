"""Command-line entry point for PG-7.1 security preflight."""
from __future__ import annotations

import sys
from pathlib import Path

# Resolve the repository root independently of the caller's working directory.
PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROJECT_ROOT_TEXT = str(PROJECT_ROOT)

if PROJECT_ROOT_TEXT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT_TEXT)

from tools.database_migration.pg7_preflight import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())