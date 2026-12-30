"""Restrict SQLite connections in explicitly guarded regression processes."""
import atexit
import ipaddress
import json
import os
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname


if os.environ.get("XACIONA_TEST_SQLITE_ROOT"):
    root = Path(os.environ["XACIONA_TEST_SQLITE_ROOT"]).resolve()
    counts = {"pid": os.getpid(), "allowed": 0, "denied": 0, "denied_file_opens": 0, "denied_network": 0}

    def loopback(host):
        if host in (None, "localhost", b"localhost"):
            return True
        try:
            return ipaddress.ip_address(os.fsdecode(host).split("%", 1)[0]).is_loopback
        except (ValueError, TypeError):
            return False

    def guard(event, args):
        host = None
        if event == "socket.getaddrinfo":
            host = args[0]
        elif event == "socket.connect" and isinstance(args[1], tuple):
            host = args[1][0]
        if host is not None and not loopback(host):
            counts["denied_network"] += 1
            raise PermissionError("External network access is disabled in regression tests")
        if event == "open" and isinstance(args[0], (str, bytes, os.PathLike)):
            filename = os.fsdecode(args[0])
            if filename.lower().endswith((".db", ".sqlite", ".sqlite3", ".db-wal", ".db-shm")):
                if not Path(filename).resolve().is_relative_to(root):
                    counts["denied_file_opens"] += 1
                    raise PermissionError("Database file access is outside the test sandbox")
        if event != "sqlite3.connect":
            return
        database = os.fsdecode(args[0])
        if database == ":memory:":
            counts["allowed"] += 1
            return
        if database.startswith("file:"):
            parsed = urlsplit(database)
            if parsed.netloc not in ("", "localhost"):
                counts["denied"] += 1
                raise PermissionError("SQLite URI authority is outside the test sandbox")
            database = url2pathname(unquote(parsed.path))
        path = Path(database).resolve()
        if not path.is_relative_to(root):
            counts["denied"] += 1
            raise PermissionError("SQLite connection is outside the test sandbox")
        counts["allowed"] += 1

    def record():
        with (root / f"sqlite-guard-{os.getpid()}.json").open("w", encoding="utf-8") as stream:
            json.dump(counts, stream)

    sys.addaudithook(guard)
    sys._xaciona_sqlite_guard_active = True
    atexit.register(record)
