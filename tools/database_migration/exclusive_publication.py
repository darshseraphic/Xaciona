"""Publish a fully written sibling file atomically without overwriting a destination."""
from __future__ import annotations

import os
from pathlib import Path


def publish_exclusive(temporary: Path, destination: Path) -> bool:
    """Publish on the same filesystem. The caller owns temporary-file cleanup.

    Return whether the caller still owns the temporary name. Windows rename
    fails if the destination exists. POSIX rename can replace it, so use a
    hard link on POSIX. Neither path uses a check-then-write sequence.
    """
    if os.name == "nt":
        os.rename(temporary, destination)
        return False
    os.link(temporary, destination)
    return True
