"""Opt-in, secret-free timings for the Windows native rehearsal."""
from contextlib import contextmanager
from datetime import datetime, timezone
import os
import time


def _stamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@contextmanager
def stage(name, *, enabled=None):
    """Use fixed stage names only. Never pass commands, paths or credentials."""
    if enabled is None:
        enabled = os.environ.get("XACIONA_NATIVE_STAGE_TRACE") == "1"
    if not enabled:
        yield
        return
    started = time.monotonic()
    print(f"[native-stage] START {name} {_stamp()}", flush=True)
    try:
        yield
    except BaseException as exc:
        print(f"[native-stage] FAIL {name} {_stamp()} elapsed={time.monotonic()-started:.3f}s "
              f"type={type(exc).__name__}", flush=True)
        raise
    else:
        print(f"[native-stage] OK {name} {_stamp()} elapsed={time.monotonic()-started:.3f}s", flush=True)
