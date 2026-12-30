#!/usr/bin/env python3
"""Apply the PG-9.4 DR-08 Windows nonblocking-connect diagnostic fix.

This patcher changes only scripts/database/pg94_operational_acceptance.py.
It creates a timestamped backup before writing and refuses ambiguous matches.
It does not connect to PostgreSQL or modify any service, database, credential,
ACL, environment setting, or application backend configuration.
"""
from __future__ import annotations

import datetime as dt
import re
import shutil
import sys
from pathlib import Path

TARGET = Path("scripts/database/pg94_operational_acceptance.py")

# Match only the DR-08 probe that sets a 1-second timeout and then tests
# expected_failure_observed. The separate DR-02 probe uses a 0.5-second timeout.
PATTERN = re.compile(
    r"(?m)^(?P<indent>[ \t]*)probe = socket\.socket\(socket\.AF_INET, socket\.SOCK_STREAM\)\n"
    r"(?P=indent)try:\n"
    r"(?P=indent)[ \t]+probe\.settimeout\(1\.0\)\n"
    r"(?P=indent)[ \t]+probe_error_code = int\(probe\.connect_ex\(\(\"127\.0\.0\.1\", closed_port\)\)\)\n"
    r"(?P=indent)[ \t]+# WinSock WSAECONNREFUSED is 10061; POSIX ECONNREFUSED is 111\.\n"
    r"(?P=indent)[ \t]+expected_failure_observed = probe_error_code in \{errno\.ECONNREFUSED, 10061\}\n"
    r"(?P=indent)finally:\n"
    r"(?P=indent)[ \t]+probe\.close\(\)\n"
    r"(?P=indent)if not expected_failure_observed:",
)

REPLACEMENT = '''{indent}probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
{indent}initial_probe_error_code = None
{indent}try:
{indent}    # Use a non-blocking connect and complete it through select(). On
{indent}    # Windows, connect_ex() may return WSAEWOULDBLOCK (10035) while the
{indent}    # connection is still pending; that is not the final socket result.
{indent}    probe.setblocking(False)
{indent}    initial_probe_error_code = int(probe.connect_ex(("127.0.0.1", closed_port)))
{indent}    refusal_codes = {{errno.ECONNREFUSED, 10061}}  # POSIX / WinSock
{indent}    pending_codes = {{
{indent}        getattr(errno, "EINPROGRESS", 115),
{indent}        getattr(errno, "EWOULDBLOCK", 10035),
{indent}        getattr(errno, "EALREADY", 114),
{indent}        10035,  # WSAEWOULDBLOCK
{indent}        10036,  # WSAEINPROGRESS
{indent}        10037,  # WSAEALREADY
{indent}    }}
{indent}    if initial_probe_error_code in refusal_codes:
{indent}        probe_error_code = initial_probe_error_code
{indent}        expected_failure_observed = True
{indent}    elif initial_probe_error_code in pending_codes:
{indent}        import select
{indent}
{indent}        _readable, writable, exceptional = select.select([], [probe], [probe], 2.0)
{indent}        if writable or exceptional:
{indent}            # SO_ERROR contains the completed connect result. This turns
{indent}            # an initial 10035 into the final 10061 refusal on WinSock.
{indent}            probe_error_code = int(probe.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR))
{indent}            expected_failure_observed = probe_error_code in refusal_codes
{indent}        else:
{indent}            # The connect did not complete within the bounded observation
{indent}            # window. Preserve the pending code; do not call it a refusal.
{indent}            probe_error_code = initial_probe_error_code
{indent}            expected_failure_observed = False
{indent}    else:
{indent}        probe_error_code = initial_probe_error_code
{indent}        expected_failure_observed = False
{indent}finally:
{indent}    probe.close()
{indent}if not expected_failure_observed:'''


def main() -> int:
    path = Path.cwd() / TARGET
    if not path.is_file():
        print(f"ERROR: target file not found: {path}", file=sys.stderr)
        print("Run this script from the Xaciona repository root.", file=sys.stderr)
        return 2

    source = path.read_text(encoding="utf-8")
    matches = list(PATTERN.finditer(source))
    if len(matches) != 1:
        print(
            f"ERROR: expected exactly one original DR-08 socket-probe block; found {len(matches)}.",
            file=sys.stderr,
        )
        print("No file was changed. Inspect the current DR-08 implementation before patching.", file=sys.stderr)
        return 3

    match = matches[0]
    indent = match.group("indent")
    replacement = REPLACEMENT.format(indent=indent)
    updated = source[: match.start()] + replacement + source[match.end() :]

    if updated == source:
        print("No change required.")
        return 0

    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = path.with_name(f"{path.name}.pre-dr08-winsock-{stamp}.bak")
    shutil.copy2(path, backup)
    path.write_text(updated, encoding="utf-8", newline="")

    print("PG-9.4 DR-08 WinSock probe fix applied.")
    print(f"Updated: {path}")
    print(f"Backup : {backup}")
    print("Only the DR-08 loopback socket-probe logic was changed.")
    print("No PostgreSQL connection, service, ACL, credential, database, or backend setting was changed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
