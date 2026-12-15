"""Repository-root-aware CLI for XACIONA PG-6 files/uploads/approvals/polls."""
from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tools.database_migration.pg6_files_polls import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main())
