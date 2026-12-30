"""Read-only rehearsal preparation, target inspection and strict row reconciliation.

Imports remain the responsibility of the existing PG-4 through PG-7 tools.
No application connection settings are used to select a destination.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import sqlite3
import stat
from contextlib import closing
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from app.database.backends.postgresql_schema import validate_postgresql_schema
from scripts.database.pg9_cross_system_acceptance import summarize_migration_ledger
from . import pg4_account_state, pg4_accounts, pg5_preflight, pg6_files_polls, pg7_preflight

TARGET = re.compile(r"xaciona_pg42_rehearsal_[a-z0-9]{8,32}_test\Z")
HOSTS = frozenset({"127.0.0.1", "::1"})
SCHEMA_LEDGER = "xaciona_schema_migrations"
SPECS = {"users": pg4_accounts.USER_COLUMNS}
SPECS.update({s.name: s.columns for s in pg4_account_state.TABLE_SPECS})
SPECS.update({s.name: s.columns for s in pg5_preflight.TABLE_SPECS})
SPECS.update({s.name: s.columns for s in pg6_files_polls.TABLE_SPECS})
SPECS.update(pg7_preflight.SECURITY_TABLES)
SPECS["server_settings"] = ("key", "value", "updated_at", "updated_by_user_id")
KEYS = {"users": ("id",), "server_settings": ("key",), **pg7_preflight.ORDER_BY}
for phase in (pg4_account_state, pg5_preflight, pg6_files_polls):
    KEYS.update({s.name: s.order_by for s in phase.TABLE_SPECS})
SETTING_KEYS = ("rate_limit_key_check", "rate_limit_last_cleanup_at", "storage_limit_gb")


class RehearsalError(RuntimeError):
    """A safe, non-secret rehearsal diagnostic."""


def validate_target(host: str, port: int, database: str) -> None:
    if host not in HOSTS or not 1 <= port <= 65535 or not TARGET.fullmatch(database):
        raise RehearsalError("Select a literal loopback address, valid port and dedicated rehearsal test database.")


def safe_file(path: Path) -> Path:
    path = Path(os.path.abspath(path))
    for component in reversed((path, *path.parents)):
        info = component.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise RehearsalError("Symbolic links and reparse points are not permitted.")
    if not stat.S_ISREG(path.stat().st_mode):
        raise RehearsalError("The SQLite source must be a regular file.")
    return path


def open_source(path: Path) -> sqlite3.Connection:
    uri = safe_file(path).as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("BEGIN")
        return conn
    except BaseException:
        conn.close()
        raise


def inventory_custom_backup(path: Path, expected_sha256: str | None = None) -> dict[str, Any]:
    """Inventory a PostgreSQL custom-format archive without opening a database."""
    if expected_sha256 is not None and not re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha256):
        raise RehearsalError("The expected backup checksum must be a SHA-256 hex digest.")
    digest = hashlib.sha256()
    size = 0
    with safe_file(path).open("rb") as stream:
        header = stream.read(5)
        if header != b"PGDMP":
            raise RehearsalError("The backup is not a PostgreSQL custom-format archive.")
        digest.update(header)
        size += len(header)
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    checksum = digest.hexdigest()
    matched = expected_sha256 is None or hmac.compare_digest(checksum, expected_sha256.lower())
    return {"status": "passed" if matched else "blocked", "bytes": size, "sha256": checksum,
            "checksum_verified": expected_sha256 is not None and matched,
            "restore_verified": False, "format": "postgresql_custom"}


def quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def inventory(conn: sqlite3.Connection) -> dict[str, Any]:
    objects = conn.execute("SELECT type,name,sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name").fetchall()
    tables = {}
    for obj in objects:
        if obj["type"] != "table":
            continue
        name = obj["name"]
        quoted = quote_identifier(name)
        columns = [dict(row) for row in conn.execute(f"PRAGMA table_xinfo({quoted})")]
        indexes = []
        for row in conn.execute(f"PRAGMA index_list({quoted})"):
            item = dict(row)
            item["columns"] = [dict(c) for c in conn.execute(f"PRAGMA index_xinfo({quote_identifier(row['name'])})")]
            indexes.append(item)
        tables[name] = {
            "rows": conn.execute(f"SELECT count(*) FROM {quoted}").fetchone()[0],
            "columns": columns,
            "primary_key": [c["name"] for c in sorted(columns, key=lambda c: c["pk"]) if c["pk"]],
            "foreign_keys": [dict(row) for row in conn.execute(f"PRAGMA foreign_key_list({quoted})")],
            "indexes": indexes,
            "sqlite_specific": [word for word in ("WITHOUT ROWID", "STRICT", "AUTOINCREMENT", "COLLATE NOCASE", "GENERATED")
                                if word in (obj["sql"] or "").upper()],
            "migration_columns": list(SPECS.get(name, ())),
            "unmapped_columns": sorted({c["name"] for c in columns} - set(SPECS.get(name, ()))) if name in SPECS else [],
        }
    integrity = [row[0] for row in conn.execute("PRAGMA integrity_check")]
    return {
        "user_version": conn.execute("PRAGMA user_version").fetchone()[0],
        "schema_version": conn.execute("PRAGMA schema_version").fetchone()[0],
        "integrity_ok": integrity == ["ok"],
        "foreign_key_violations": sum(1 for _ in conn.execute("PRAGMA foreign_key_check")),
        "tables": tables,
        "views": [o["name"] for o in objects if o["type"] == "view"],
        "triggers": [o["name"] for o in objects if o["type"] == "trigger"],
        "unclassified_tables": sorted(set(tables) - set(SPECS) - {SCHEMA_LEDGER}),
    }


def create_snapshot(source: Path, destination: Path) -> dict[str, Any]:
    """Copy an explicitly supplied source through SQLite's consistent backup API.

    The destination must be new and its parent must already exist. Existing
    files are never replaced. A failed copy is retained for inspection.
    """
    destination = Path(os.path.abspath(destination))
    parent = destination.parent
    for component in reversed((parent, *parent.parents)):
        info = component.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise RehearsalError("Snapshot destination must not traverse links or reparse points.")
    with closing(open_source(source)) as src:
        fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        with closing(sqlite3.connect(destination)) as dst:
            src.backup(dst)
    with closing(open_source(destination)) as snapshot:
        result = inventory(snapshot)
    return {"status": "passed" if result["integrity_ok"] and not result["foreign_key_violations"] else "blocked",
            "source_opened_read_only": True, "inventory": result}


def prepare_snapshot(source: Path, destination: Path) -> dict[str, Any]:
    """Create a separate migration copy with the PG-5 legacy schema default.

    The current SQLite schema does not use deleted_for_everyone. PostgreSQL
    defines it with default 0. Do not infer historical deletion state from it.
    """
    result = create_snapshot(source, destination)
    if result["status"] != "passed":
        return result
    with closing(sqlite3.connect(destination)) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(messages)")}
        if not columns:
            raise RehearsalError("The source has no messages table.")
        changed = "deleted_for_everyone" not in columns
        if changed:
            conn.execute("ALTER TABLE messages ADD COLUMN deleted_for_everyone INTEGER NOT NULL DEFAULT 0")
            conn.commit()
    with closing(open_source(destination)) as conn:
        result["inventory"] = inventory(conn)
    result["transformations"] = ([{"table": "messages", "column": "deleted_for_everyone",
                                   "rule": "PostgreSQL schema default 0; no historical state inferred"}]
                                if changed else [])
    return result


def connect_target(host: str, port: int, database: str, password: str, root_cert: str, *, writable: bool = False) -> Any:
    validate_target(host, port, database)
    if not password or not root_cert:
        raise RehearsalError("A dedicated rehearsal password and trusted CA file are required.")
    # libpq service/options can alter connection behavior even with explicit fields.
    if any(k.upper() in {"PGSERVICE", "PGSERVICEFILE", "PGOPTIONS"} and v for k, v in os.environ.items()):
        raise RehearsalError("Remove inherited libpq service and options settings for rehearsal.")
    import psycopg
    from psycopg.rows import dict_row
    return psycopg.connect(host=host, hostaddr=host, port=port, dbname=database,
                           user="xaciona_migrator", password=password, sslmode="verify-full", gssencmode="disable",
                           sslrootcert=root_cert, connect_timeout=10,
                           options="-c default_transaction_read_only=" + ("off" if writable else "on"),
                           row_factory=dict_row)


def inspect_target(conn: Any, host: str, port: int, database: str, *, require_empty: bool,
                   migration_limit: int | None = None) -> dict[str, Any]:
    validate_target(host, port, database)
    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    identity = conn.execute("SELECT current_database() AS db, session_user AS role, "
                            "host(inet_server_addr()) AS address, inet_server_port() AS port, "
                            "current_setting('server_version_num')::int AS version, "
                            "current_setting('transaction_read_only') AS read_only").fetchone()
    if (not identity or identity["db"] != database or identity["role"] != "xaciona_migrator"
        or identity["address"] != host
        or identity["port"] != port or identity["read_only"] != "on"):
        raise RehearsalError("Connected target identity or transaction mode does not match the rehearsal selection.")
    conn.execute("SET LOCAL ROLE xaciona_owner")
    conn.execute("SET LOCAL search_path TO xaciona, pg_catalog")
    role = conn.execute("SELECT current_user AS role, current_schema() AS schema").fetchone()
    if role["role"] != "xaciona_owner" or role["schema"] != "xaciona":
        raise RehearsalError("The rehearsal owner role or schema is unavailable.")
    schema = validate_postgresql_schema(conn)
    from app.database.backends.postgresql_migrations import POSTGRESQL_MIGRATIONS
    if migration_limit not in (None, 2, 4):
        raise RehearsalError("Unsupported rehearsal migration boundary.")
    registry = POSTGRESQL_MIGRATIONS if migration_limit is None else POSTGRESQL_MIGRATIONS[:migration_limit]
    if SCHEMA_LEDGER not in schema.missing_tables:
        records = conn.execute("SELECT version,name,checksum FROM xaciona.xaciona_schema_migrations ORDER BY version").fetchall()
        ledger = summarize_migration_ledger(records) if migration_limit is None else summarize_migration_ledger(records, registry)
    else:
        ledger = {"status": "blocked"}
    invalid_fks = conn.execute("SELECT count(*) AS n FROM pg_catalog.pg_constraint c "
                               "JOIN pg_catalog.pg_namespace n ON n.oid=c.connamespace "
                               "WHERE n.nspname='xaciona' AND c.contype='f' AND NOT c.convalidated").fetchone()["n"]
    role = conn.execute("SELECT rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls,rolinherit, "
                        "EXISTS(SELECT 1 FROM pg_catalog.pg_auth_members m WHERE m.member=r.oid) AS memberships "
                        "FROM pg_catalog.pg_roles r WHERE rolname='xaciona_app'").fetchone()
    privileges = {}
    if schema.is_valid and role:
        privileges = dict(conn.execute(
            "SELECT has_schema_privilege('xaciona_app','xaciona','USAGE') AS schema_usage, "
            "has_schema_privilege('xaciona_app','xaciona','CREATE') AS schema_create, "
            "has_database_privilege('xaciona_app',current_database(),'TEMP') AS database_temp, "
            "has_table_privilege('xaciona_app','xaciona.xaciona_schema_migrations','SELECT') AS ledger_select"
        ).fetchone())
        privileges["application_tables_select"] = all(conn.execute(
            "SELECT has_table_privilege('xaciona_app',%s,'SELECT') AS allowed", ("xaciona." + t,)
        ).fetchone()["allowed"] for t in ("users", "groups", "messages", "files", "polls"))
    role_ok = bool(role and role["rolcanlogin"] and not any(role[k] for k in (
        "rolsuper", "rolcreatedb", "rolcreaterole", "rolreplication", "rolbypassrls", "rolinherit", "memberships")))
    permission_ok = bool(privileges and privileges["schema_usage"] and privileges["application_tables_select"]
                         and not any(privileges[k] for k in ("schema_create", "database_temp", "ledger_select")))
    constraints = [dict(row) for row in conn.execute(
        "SELECT t.relname AS table_name,c.conname AS name,c.contype AS type,c.convalidated AS validated, "
        "pg_catalog.pg_get_constraintdef(c.oid) AS definition FROM pg_catalog.pg_constraint c "
        "JOIN pg_catalog.pg_class t ON t.oid=c.conrelid JOIN pg_catalog.pg_namespace n ON n.oid=t.relnamespace "
        "WHERE n.nspname='xaciona' ORDER BY t.relname,c.conname")]
    indexes = [dict(row) for row in conn.execute(
        "SELECT t.relname AS table_name,i.relname AS name,x.indisunique AS is_unique,x.indisvalid AS valid, "
        "pg_catalog.pg_get_indexdef(i.oid) AS definition FROM pg_catalog.pg_index x "
        "JOIN pg_catalog.pg_class t ON t.oid=x.indrelid JOIN pg_catalog.pg_class i ON i.oid=x.indexrelid "
        "JOIN pg_catalog.pg_namespace n ON n.oid=t.relnamespace WHERE n.nspname='xaciona' "
        "ORDER BY t.relname,i.relname")]
    extensions = [row["extname"] for row in conn.execute("SELECT extname FROM pg_catalog.pg_extension ORDER BY extname")]
    counts = {}
    if require_empty and schema.is_valid:
        for table in sorted(SPECS):
            counts[table] = conn.execute(f"SELECT count(*) AS n FROM xaciona.{table}").fetchone()["n"]
    passed = (180000 <= identity["version"] < 190000 and schema.is_valid and ledger["status"] == "passed"
              and role_ok and permission_ok and not invalid_fks and not any(counts.values()))
    return {"status": "passed" if passed else "blocked", "database": database, "server_version_num": identity["version"],
            "schema_valid": schema.is_valid, "missing_tables": schema.missing_tables,
            "missing_columns": schema.missing_columns, "missing_indexes": schema.missing_indexes,
            "ledger": ledger, "unvalidated_foreign_keys": invalid_fks, "initial_row_counts": counts,
            "application_role_restricted": role_ok, "application_privileges": privileges,
            "constraints": constraints, "indexes": indexes, "extensions": extensions,
            "required_empty": require_empty}


def multiset(rows: Iterable[Sequence[Any]]) -> tuple[int, int, int]:
    """Order-independent, bounded-memory digest of typed rows, including duplicates."""
    count = total = xor = 0
    for row in rows:
        digest = hashlib.sha256()
        pg7_preflight._hash_record(digest, row)
        value = int.from_bytes(digest.digest(), "big")
        count += 1
        total = (total + value) % (1 << 256)
        xor ^= value
    return count, total, xor


def migrate_storage_setting(source: Any, target: Any, host: str, port: int, database: str, *,
                            migration_limit: int | None = None) -> dict[str, Any]:
    """Copy the application storage limit into an explicitly selected rehearsal.

    The caller owns the transaction. Existing unequal rows are never overwritten.
    """
    validate_target(host, port, database)
    columns = ("key", "value", "updated_at", "updated_by_user_id")
    rows = source.execute("SELECT key,value,updated_at,updated_by_user_id FROM server_settings "
                          "WHERE key='storage_limit_gb'").fetchall()
    if len(rows) > 1:
        raise RehearsalError("The source setting is not unique.")
    identity = target.execute("SELECT current_database() AS db, session_user AS role, "
                              "host(inet_server_addr()) AS address, inet_server_port() AS port, "
                              "current_setting('transaction_read_only') AS read_only, "
                              "current_setting('server_version_num')::int AS version").fetchone()
    if (not identity or identity["db"] != database or identity["role"] != "xaciona_migrator"
        or identity["address"] != host
        or identity["port"] != port or identity["read_only"] != "off"
        or not 180000 <= identity["version"] < 190000):
        raise RehearsalError("Write target identity or transaction mode is not the selected rehearsal target.")
    target.execute("SET LOCAL ROLE xaciona_owner")
    target.execute("SET LOCAL search_path TO xaciona, pg_catalog")
    role = target.execute("SELECT current_user AS role, current_schema() AS schema").fetchone()
    if role["role"] != "xaciona_owner" or role["schema"] != "xaciona":
        raise RehearsalError("The rehearsal owner role or schema is unavailable.")
    if not validate_postgresql_schema(target).is_valid:
        raise RehearsalError("The rehearsal schema is incomplete.")
    from app.database.backends.postgresql_migrations import POSTGRESQL_MIGRATIONS
    if migration_limit not in (None, 2, 4):
        raise RehearsalError("Unsupported rehearsal migration boundary.")
    registry = POSTGRESQL_MIGRATIONS if migration_limit is None else POSTGRESQL_MIGRATIONS[:migration_limit]
    records = target.execute(
        "SELECT version,name,checksum FROM xaciona.xaciona_schema_migrations ORDER BY version").fetchall()
    ledger = summarize_migration_ledger(records) if migration_limit is None else summarize_migration_ledger(records, registry)
    if ledger["status"] != "passed":
        raise RehearsalError("The rehearsal migration ledger is incomplete.")
    target.execute("SELECT pg_advisory_xact_lock(hashtext(current_database()), 101001)")
    query = ("SELECT key,value,updated_at,updated_by_user_id FROM xaciona.server_settings "
             "WHERE key='storage_limit_gb'")
    existing = target.execute(query).fetchone()
    if existing is not None:
        if not rows or tuple(existing[c] for c in columns) != tuple(rows[0][c] for c in columns):
            raise RehearsalError("The target setting conflicts with the source; no overwrite is permitted.")
        return {"status": "passed", "action": "already_identical"}
    if not rows:
        return {"status": "passed", "action": "source_absent"}
    target.execute("INSERT INTO xaciona.server_settings (key,value,updated_at,updated_by_user_id) "
                   "VALUES (%s,%s,%s,%s)", tuple(rows[0][c] for c in columns))
    copied = target.execute(query).fetchone()
    if copied is None or tuple(copied[c] for c in columns) != tuple(rows[0][c] for c in columns):
        raise RehearsalError("The copied setting failed verification.")
    return {"status": "passed", "action": "inserted"}


def reconcile(source: Any, target: Any, *, session_cutoff: int) -> dict[str, Any]:
    """Compare all migrated columns; expired sessions/challenges follow PG-4's cutoff.

    Reports contain counts and equality only, never row values or digests.
    File payloads and cryptographic key continuity require the existing PG-6/7
    verification reports in addition to this table comparison.
    """
    if isinstance(session_cutoff, bool) or not isinstance(session_cutoff, int) or session_cutoff < 0:
        raise RehearsalError("Use the exact nonnegative epoch cutoff from the PG-4 account-state migration.")
    results = {}
    for table, columns in sorted(SPECS.items()):
        selected = ",".join(columns)
        predicate = ""
        params: tuple[Any, ...] = ()
        if table in {"sessions", "login_challenges"}:
            predicate, params = " WHERE expires_at > ?", (session_cutoff,)
        elif table == "server_settings":
            predicate, params = " WHERE key IN (?,?,?)", SETTING_KEYS
        src_rows = source.execute(f"SELECT {selected} FROM {table}{predicate}", params)
        src = multiset(tuple(row[c] for c in columns) for row in src_rows)
        target_predicate = predicate.replace("?", "%s")
        # A named PostgreSQL cursor bounds client-side memory for large tables.
        with target.cursor(name="pg10_reconcile_" + table) as cursor:
            cursor.execute(f"SELECT {selected} FROM xaciona.{table}{target_predicate}", params)
            dst = multiset(tuple(row[c] for c in columns) for row in cursor)
        results[table] = {"source_rows": src[0], "target_rows": dst[0], "match": src == dst,
                          "classification": "matched" if src == dst else "unresolved_discrepancy"}
        if src != dst:
            keys = ",".join(KEYS[table])
            source_groups = source.execute(f"SELECT {keys},count(*) AS n FROM {table}{predicate} GROUP BY {keys}", params)
            source_duplicates = 0
            def source_keys():
                nonlocal source_duplicates
                for row in source_groups:
                    source_duplicates += int(row["n"]) - 1
                    yield tuple(row[c] for c in KEYS[table])
            source_key_digest = multiset(source_keys())
            target_duplicates = 0
            with target.cursor(name="pg10_keys_" + table) as cursor:
                cursor.execute(f"SELECT {keys},count(*) AS n FROM xaciona.{table}{target_predicate} GROUP BY {keys}", params)
                def target_keys():
                    nonlocal target_duplicates
                    for row in cursor:
                        target_duplicates += int(row["n"]) - 1
                        yield tuple(row[c] for c in KEYS[table])
                target_key_digest = multiset(target_keys())
            results[table].update({"classification": "value_mismatch" if source_key_digest == target_key_digest
                                   else "key_coverage_mismatch", "source_duplicate_rows": source_duplicates,
                                   "target_duplicate_rows": target_duplicates, "key_coverage_match": source_key_digest == target_key_digest})
    unknown_tables = sorted({r[0] for r in source.execute(
        "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'")} - set(SPECS) - {SCHEMA_LEDGER})
    extra_source_settings = source.execute("SELECT count(*) FROM server_settings WHERE key NOT IN (?,?,?)", SETTING_KEYS).fetchone()[0]
    extra_target_settings = target.execute("SELECT count(*) AS n FROM xaciona.server_settings WHERE key NOT IN (%s,%s,%s)", SETTING_KEYS).fetchone()["n"]
    passed = all(r["match"] for r in results.values()) and not (unknown_tables or extra_source_settings or extra_target_settings)
    return {"status": "passed" if passed else "blocked", "unclassified_tables": unknown_tables,
            "unclassified_settings": {"source_rows": extra_source_settings, "target_rows": extra_target_settings},
            "session_cutoff": session_cutoff, "tables": results,
            "additional_evidence_required": ["PG-6 payload hashes and documented exclusions", "PG-7 key and audit-chain verification",
                                             "constraint, index and sequence verification"]}
