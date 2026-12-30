"""Additional endpoint gate for explicitly selected disposable PG-7 rehearsals."""
from __future__ import annotations

import os
import re


def permits_disposable_port(settings) -> bool:
    """Leave the historical 5432 gate unchanged unless a private TLS target is selected.

    The rehearsal launcher independently verifies the new cluster's data directory
    before setting this variable. This exception never permits a remote host.
    """
    port = os.environ.get("XACIONA_PG7_DISPOSABLE_PORT", "")
    return (
        1 <= len(port) <= 5
        and port.isdecimal()
        and 1024 <= int(port) <= 65535
        and int(port) == settings.postgres_port
        and settings.postgres_host == "127.0.0.1"
        and bool(re.fullmatch(r"xaciona_pg42_rehearsal_[0-9a-f]{12}_test", settings.postgres_database))
        and settings.postgres_ssl_mode == "verify-full"
        and bool(settings.postgres_ssl_root_cert)
    )
