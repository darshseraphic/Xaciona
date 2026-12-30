"""Optional maintenance gate for a coordinated, operator-controlled shutdown."""
from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path

from starlette.responses import JSONResponse

_blocked_startups = 0


@contextmanager
def block_until_restart():
    """A process started in maintenance must restart before serving traffic."""
    global _blocked_startups
    _blocked_startups += 1
    try:
        yield
    finally:
        _blocked_startups -= 1


def maintenance_active() -> bool:
    if _blocked_startups:
        return True
    configured = os.environ.get("XACIONA_MAINTENANCE_FILE", "").strip()
    if not configured:
        return False
    path = Path(configured)
    # Invalid or inaccessible configuration fails closed.
    if not path.is_absolute():
        return True
    try:
        if not path.parent.is_dir():
            return True
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True  # A present marker, including an unsafe link, blocks traffic.


async def maintenance_http(request, call_next):
    if maintenance_active():
        return JSONResponse({"status": "maintenance"}, status_code=503,
                            headers={"Retry-After": "60", "Cache-Control": "no-store"})
    return await call_next(request)
