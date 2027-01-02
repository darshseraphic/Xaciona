"""Capture nonsecret PG-9.5 run provenance from the checkout and private cluster."""
from __future__ import annotations

import re
import subprocess

from scripts.database.pg95_disposable import ROOT, clean_environment


def git_snapshot() -> tuple[str, bool]:
    """Fail closed if Git cannot identify the checkout. Never emit status paths."""
    def git(*args):
        try:
            return subprocess.run(["git", *args], cwd=ROOT, env=clean_environment(),
                                  capture_output=True, check=True, timeout=15).stdout
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError("Git provenance unavailable") from exc

    commit = git("rev-parse", "--verify", "HEAD").decode("ascii").strip()
    if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", commit):
        raise RuntimeError("Invalid Git commit")
    clean = not git("status", "--porcelain=v1", "--untracked-files=normal")
    return commit, clean


def database_provenance(identity: dict) -> dict:
    """Read identity from the private TLS connection, never from a server label."""
    import psycopg

    with psycopg.connect(dbname=identity["database"], **identity["admin"]) as conn:
        database, version, version_num, system_id = conn.execute(
            "SELECT current_database(), current_setting('server_version'), "
            "current_setting('server_version_num')::integer, "
            "system_identifier::text FROM pg_control_system()"
        ).fetchone()
    if database != identity["database"] or not 180000 <= version_num < 190000 or not system_id.isdecimal():
        raise RuntimeError("Unexpected private PostgreSQL identity")
    return {"database": database, "postgresql_version": version, "system_identifier": system_id}


def finish_git_provenance(start: tuple[str, bool]) -> dict:
    """A checkout changed during the run is not a clean run, even if now clean."""
    try:
        end = git_snapshot()
    except RuntimeError:
        end = (None, False)
    return {"git_commit": start[0], "working_tree_clean": start[1] and end[1] and start[0] == end[0]}
