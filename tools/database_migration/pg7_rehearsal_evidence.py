"""Sanitized, live-only WP-5 integrity checks on explicitly disposable databases."""
from __future__ import annotations

import contextlib
import itertools
import re
import secrets
import sqlite3
import time
from pathlib import Path

from tools.database_migration.pg7_preflight import ORDER_BY, SECURITY_TABLES


def check_identity(conn, database: str, port: int) -> None:
    if not re.fullmatch(r"xaciona_pg42_rehearsal_[0-9a-f]{12}_test", database):
        raise ValueError("Disposable database identity required")
    row = conn.execute("SELECT current_database() AS db, session_user AS role, "
        "host(inet_server_addr()) AS host, inet_server_port() AS port, "
        "(SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()) AS tls").fetchone()
    if dict(row) != {"db": database, "role": "xaciona_migrator", "host": "127.0.0.1", "port": port, "tls": True}:
        raise ValueError("Unexpected disposable database connection")


def _value(value):
    return bytes(value) if isinstance(value, (bytes, bytearray, memoryview)) else value


class _AuditReader:
    """Adapt read-only application qmark queries to a dict-row psycopg connection."""
    def __init__(self, connection):
        self.connection = connection

    def execute(self, query, params=()):
        return self.connection.execute(query.replace("?", "%s"), params)


def compare_table(source, target, table: str, columns: tuple[str, ...], order: tuple[str, ...],
                  predicate: str = "") -> dict:
    selected, ordering = ",".join(columns), ",".join(order)
    a = source.execute(f"SELECT {selected} FROM {table} {predicate} ORDER BY {ordering}")
    b = target.execute(f"SELECT {selected} FROM xaciona.{table} {predicate} ORDER BY {ordering}")
    sentinel = object()
    left = right = 0
    match = True
    for x, y in itertools.zip_longest(a, b, fillvalue=sentinel):
        if x is not sentinel:
            left += 1
        if y is not sentinel:
            right += 1
        if x is sentinel or y is sentinel or any(_value(x[c]) != _value(y[c]) for c in columns):
            match = False
    keys = ",".join(order)
    duplicates = []
    for connection, qualified in ((source, table), (target, "xaciona." + table)):
        row = connection.execute(f"SELECT count(*) AS n FROM (SELECT {keys} FROM {qualified} "
                                 f"{predicate} GROUP BY {keys} HAVING count(*)>1) AS duplicates").fetchone()
        duplicates.append(int(row["n"]))
    return {"source_rows": left, "target_rows": right, "all_fields_match": match,
            "source_duplicate_keys": duplicates[0], "target_duplicate_keys": duplicates[1]}


def reconcile_security(source, target) -> dict:
    tables = {table: compare_table(source, target, table, columns, ORDER_BY[table])
              for table, columns in SECURITY_TABLES.items()}
    tables["users_totp"] = compare_table(source, target, "users",
        ("id", "totp_enabled", "totp_secret_enc", "totp_pending_secret_enc", "totp_last_counter"), ("id",))
    tables["security_settings"] = compare_table(source, target, "server_settings",
        ("key", "value", "updated_at", "updated_by_user_id"), ("key",),
        "WHERE key IN ('rate_limit_key_check','rate_limit_last_cleanup_at')")
    return {"status": "passed" if all(t["all_fields_match"] and not t["source_duplicate_keys"]
            and not t["target_duplicate_keys"] for t in tables.values()) else "failed",
            "tables": tables, "comparison": "all mapped fields, ordered by primary key"}


def foreign_key_parity(source, target) -> dict:
    """Compare source relationship actions with PostgreSQL for PG-7-owned tables."""
    actions = {"a": "NO ACTION", "r": "RESTRICT", "c": "CASCADE", "n": "SET NULL", "d": "SET DEFAULT"}
    differences = {}
    total = 0
    for table in (*SECURITY_TABLES, "server_settings"):
        grouped = {}
        for row in source.execute(f"PRAGMA foreign_key_list({table})"):
            entry = grouped.setdefault(row["id"], {"table": row["table"], "update": row["on_update"],
                "delete": row["on_delete"], "columns": []})
            entry["columns"].append((row["seq"], row["from"], row["to"]))
        expected = {(g["table"], tuple((a, b) for _, a, b in sorted(g["columns"])),
                     g["update"], g["delete"]) for g in grouped.values()}
        rows = target.execute("SELECT rt.relname AS referenced_table,c.confupdtype AS upd,c.confdeltype AS del,"
            "ARRAY(SELECT a.attname FROM unnest(c.conkey) WITH ORDINALITY k(num,ord) "
            "JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=k.num ORDER BY k.ord) AS local_cols,"
            "ARRAY(SELECT a.attname FROM unnest(c.confkey) WITH ORDINALITY k(num,ord) "
            "JOIN pg_attribute a ON a.attrelid=c.confrelid AND a.attnum=k.num ORDER BY k.ord) AS remote_cols "
            "FROM pg_constraint c JOIN pg_class t ON t.oid=c.conrelid "
            "JOIN pg_namespace n ON n.oid=t.relnamespace JOIN pg_class rt ON rt.oid=c.confrelid "
            "WHERE c.contype='f' AND n.nspname='xaciona' AND t.relname=%s", (table,)).fetchall()
        actual = {(r["referenced_table"], tuple(zip(r["local_cols"], r["remote_cols"])),
                   actions[r["upd"]], actions[r["del"]]) for r in rows}
        total += len(expected)
        if expected != actual:
            differences[table] = {"source_only": len(expected - actual), "target_only": len(actual - expected)}
    return {"status": "passed" if not differences else "failed", "source_foreign_keys": total,
            "differences": differences}


def crypto_checks(source_path: Path, data: Path, database: str, port: int, password: str, cert: Path) -> dict:
    from app import audit
    from cryptography.fernet import Fernet, InvalidToken
    from tools.database_migration.pg10_rehearsal import connect_target, open_source
    from tools.database_migration.pg7_preflight import _read_key, _validate_key_marker, KEYS
    from tools.database_migration.pg7_recovery import _source_inventory, PG74Error
    from tools.database_migration.pg7_rate_limit import _verify_rate_limit_fingerprint_compatibility

    checks = {}
    old_key = audit.AUDIT_KEY_PATH
    audit.AUDIT_KEY_PATH = data / "audit.key"
    wrong_path = data.parent / "negative-security"
    wrong_path.mkdir(exist_ok=False)
    wrong_audit = wrong_path / "audit.key"
    wrong_audit.write_bytes(secrets.token_bytes(32))
    wrong_rate = secrets.token_bytes(32)
    try:
        with contextlib.closing(open_source(source_path)) as source:
            source_chain = audit.verify_chain(source)
            checks["source_chain"] = source_chain.get("status") == "verified"
            checks["linked_checkpoints"] = source_chain.get("checkpoint_count", 0) >= 2
            # Active grants are intentionally rejected by the existing PG-7.4 gate.
            with contextlib.closing(sqlite3.connect(":memory:")) as copy:
                copy.row_factory = sqlite3.Row
                source.backup(copy)
                now = int(time.time())
                copy.execute("UPDATE security_verification_grants SET issued_at=?,expires_at=?,consumed_at=NULL "
                             "WHERE token_hash=(SELECT token_hash FROM security_verification_grants LIMIT 1)",
                             (now - 1, now + 300))
                try:
                    _source_inventory(copy, now)
                    checks["active_grant_rejected"] = False
                except PG74Error:
                    checks["active_grant_rejected"] = True
            with contextlib.closing(connect_target("127.0.0.1", port, database, password, str(cert), writable=True)) as conn:
                check_identity(conn, database, port)
                conn.execute("SET LOCAL ROLE xaciona_owner")
                conn.execute("SET LOCAL search_path TO xaciona,pg_catalog")
                reader = _AuditReader(conn)
                destination_chain = audit.verify_chain(reader)
                checks["destination_chain"] = destination_chain.get("status") == "verified"
                checks["checkpoint_continuity"] = (destination_chain.get("checkpoint_count")
                    == source_chain.get("checkpoint_count") and destination_chain.get("checkpoint_count", 0) >= 2)
                checks["strict_reconciliation"] = reconcile_security(source, conn)["status"] == "passed"
                source_cipher = source.execute("SELECT totp_secret_enc FROM users WHERE totp_enabled=1 LIMIT 1").fetchone()[0]
                dest_cipher = conn.execute("SELECT totp_secret_enc FROM users WHERE totp_enabled=1 LIMIT 1").fetchone()["totp_secret_enc"]
                fernet = Fernet((data / "totp.key").read_bytes())
                plain = fernet.decrypt(bytes(dest_cipher))
                checks["totp_ciphertext_preserved"] = bytes(source_cipher) == bytes(dest_cipher)
                checks["totp_decrypts_to_source"] = plain == fernet.decrypt(bytes(source_cipher))
                try:
                    Fernet(Fernet.generate_key()).decrypt(bytes(dest_cipher))
                    checks["wrong_totp_key_rejected"] = False
                except InvalidToken:
                    checks["wrong_totp_key_rejected"] = True
                damaged = bytearray(bytes(dest_cipher))
                damaged[len(damaged) // 2] = ord("A") if damaged[len(damaged) // 2] != ord("A") else ord("B")
                try:
                    fernet.decrypt(bytes(damaged))
                    checks["altered_totp_rejected"] = False
                except InvalidToken:
                    checks["altered_totp_rejected"] = True
                marker = conn.execute("SELECT value FROM server_settings WHERE key='rate_limit_key_check'").fetchone()["value"]
                checks["rate_key_marker"] = _validate_key_marker(_read_key(data / "rate_limit.key", "rate_limit"),
                    marker, KEYS["rate_limit"]["marker_domain"]) == "verified"
                wrong_material = _read_key(data / "rate_limit.key", "rate_limit")
                from dataclasses import replace
                wrong_material = replace(wrong_material, data=wrong_rate)
                checks["wrong_rate_key_rejected"] = _validate_key_marker(wrong_material, marker,
                    KEYS["rate_limit"]["marker_domain"]) == "mismatch" and not _verify_rate_limit_fingerprint_compatibility(
                        (data / "rate_limit.key").read_bytes(), wrong_rate)
                checks["rate_fingerprint_continuity"] = _verify_rate_limit_fingerprint_compatibility(
                    (source_path.parent / "rate_limit.key").read_bytes(), (data / "rate_limit.key").read_bytes())
                conn.execute("UPDATE server_settings SET value='tampered' WHERE key='rate_limit_key_check'")
                altered_marker = conn.execute("SELECT value FROM server_settings WHERE key='rate_limit_key_check'").fetchone()["value"]
                checks["modified_rate_marker_rejected"] = _validate_key_marker(
                    _read_key(data / "rate_limit.key", "rate_limit"), altered_marker,
                    KEYS["rate_limit"]["marker_domain"]) == "mismatch"
                conn.rollback()
                audit.AUDIT_KEY_PATH = wrong_audit
                conn.execute("SET LOCAL ROLE xaciona_owner")
                conn.execute("SET LOCAL search_path TO xaciona,pg_catalog")
                checks["wrong_audit_key_rejected"] = audit.verify_chain(reader).get("reason") == "audit_key_database_mismatch"
                audit.AUDIT_KEY_PATH = data / "audit.key"
                conn.rollback()
                mutations = {
                    "altered_event_rejected": "UPDATE security_audit_events SET action_scope='tampered' WHERE id=(SELECT MIN(id) FROM security_audit_events)",
                    "missing_event_rejected": "DELETE FROM security_audit_events WHERE id=(SELECT MIN(id) FROM security_audit_events)",
                    "modified_head_rejected": "UPDATE security_audit_chain_state SET chain_head='tampered' WHERE id=1",
                    "modified_checkpoint_rejected": "UPDATE security_audit_checkpoints SET checkpoint_hash='tampered' WHERE id=(SELECT MIN(id) FROM security_audit_checkpoints)",
                }
                expected_reasons = {
                    "altered_event_rejected": "event_hash_mismatch",
                    "missing_event_rejected": "event_previous_hash_mismatch",
                    "modified_head_rejected": "chain_state_signature_mismatch",
                    "modified_checkpoint_rejected": "checkpoint_signature_mismatch",
                }
                for name, query in mutations.items():
                    try:
                        conn.execute("SET LOCAL ROLE xaciona_owner")
                        conn.execute("SET LOCAL search_path TO xaciona,pg_catalog")
                        conn.execute(query)
                        outcome = audit.verify_chain(reader)
                        checks[name] = outcome.get("status") == "failed" and outcome.get("reason") == expected_reasons[name]
                    finally:
                        conn.rollback()
                try:
                    conn.execute("SET LOCAL ROLE xaciona_owner")
                    conn.execute("DELETE FROM xaciona.security_verification_grants WHERE token_hash="
                                 "(SELECT token_hash FROM xaciona.security_verification_grants LIMIT 1)")
                    checks["missing_grant_detected"] = not compare_table(source, conn, "security_verification_grants",
                        SECURITY_TABLES["security_verification_grants"], ORDER_BY["security_verification_grants"])["all_fields_match"]
                finally:
                    conn.rollback()
                conn.execute("SET LOCAL ROLE xaciona_owner")
                conn.execute("SET LOCAL search_path TO xaciona,pg_catalog")
                checks["original_chain_unchanged"] = audit.verify_chain(reader).get("status") == "verified"
                conn.rollback()
        return {"status": "passed" if all(checks.values()) else "failed", "checks": checks}
    finally:
        audit.AUDIT_KEY_PATH = old_key


def schema_snapshot(conn) -> dict:
    """Capture catalog definitions for comparison with an independently built schema."""
    constraints = conn.execute("SELECT t.relname AS table_name,c.conname AS name,c.contype AS type,"
        "pg_get_constraintdef(c.oid,true) AS definition,c.condeferrable AS deferrable,"
        "c.condeferred AS deferred,c.convalidated AS validated FROM pg_constraint c "
        "JOIN pg_class t ON t.oid=c.conrelid JOIN pg_namespace n ON n.oid=t.relnamespace "
        "WHERE n.nspname='xaciona' ORDER BY t.relname,c.conname").fetchall()
    indexes = conn.execute("SELECT t.relname AS table_name,i.relname AS name,pg_get_indexdef(i.oid) AS definition,"
        "x.indisunique AS unique_index,x.indisvalid AS valid FROM pg_index x "
        "JOIN pg_class t ON t.oid=x.indrelid JOIN pg_class i ON i.oid=x.indexrelid "
        "JOIN pg_namespace n ON n.oid=t.relnamespace WHERE n.nspname='xaciona' ORDER BY t.relname,i.relname").fetchall()
    return {"constraints": [dict(r) for r in constraints], "indexes": [dict(r) for r in indexes]}


def compare_schema(actual, reference) -> dict:
    a, b = schema_snapshot(actual), schema_snapshot(reference)
    differences = {}
    for kind in a:
        left = {(r["table_name"], r["name"]): r for r in a[kind]}
        right = {(r["table_name"], r["name"]): r for r in b[kind]}
        differences[kind] = [f"{t}.{n}" for t, n in sorted(left.keys() | right.keys())
                             if left.get((t, n)) != right.get((t, n))]
    return {"status": "passed" if not any(differences.values()) else "failed",
            "constraints_compared": len(b["constraints"]), "indexes_compared": len(b["indexes"]),
            "foreign_keys_compared": sum(r["type"] == "f" for r in b["constraints"]),
            "differences": differences}


def sequence_checks(conn, *, advance=True) -> dict:
    """Verify ownership and optionally test nextval on a disposable restore."""
    from psycopg import sql
    rows = conn.execute("SELECT s.oid AS oid, sn.nspname AS seq_schema,s.relname AS seq_name,"
        "t.relname AS table_name,a.attname AS column_name,d.deptype,q.seqincrement,q.seqmax,q.seqcycle "
        "FROM pg_class s JOIN pg_namespace sn ON sn.oid=s.relnamespace "
        "JOIN pg_sequence q ON q.seqrelid=s.oid JOIN pg_depend d ON d.classid='pg_class'::regclass "
        "AND d.objid=s.oid AND d.deptype IN ('a','i') JOIN pg_class t ON t.oid=d.refobjid "
        "JOIN pg_attribute a ON a.attrelid=t.oid AND a.attnum=d.refobjsubid "
        "WHERE sn.nspname='xaciona' AND s.relkind='S' ORDER BY t.relname,a.attname").fetchall()
    generated_columns = conn.execute("SELECT t.relname AS table_name,a.attname AS column_name "
        "FROM pg_attribute a JOIN pg_class t ON t.oid=a.attrelid "
        "JOIN pg_namespace n ON n.oid=t.relnamespace LEFT JOIN pg_attrdef d "
        "ON d.adrelid=t.oid AND d.adnum=a.attnum WHERE n.nspname='xaciona' "
        "AND a.attnum>0 AND NOT a.attisdropped AND (a.attidentity<>'' OR "
        "pg_get_expr(d.adbin,d.adrelid) LIKE 'nextval(%')").fetchall()
    expected_columns = {(r["table_name"], r["column_name"]) for r in generated_columns}
    owned_columns = {(r["table_name"], r["column_name"]) for r in rows}
    results = {}
    for r in rows:
        seq = sql.Identifier(r["seq_schema"], r["seq_name"])
        table = sql.Identifier("xaciona", r["table_name"])
        column = sql.Identifier(r["column_name"])
        association = conn.execute("SELECT pg_get_serial_sequence(%s,%s)::regclass::oid AS name",
                                   ("xaciona." + r["table_name"], r["column_name"])).fetchone()["name"]
        state = conn.execute(sql.SQL("SELECT last_value,is_called FROM {}").format(seq)).fetchone()
        maximum = conn.execute(sql.SQL("SELECT COALESCE(MAX({}),0) AS maximum FROM {}").format(column, table)).fetchone()["maximum"]
        expected = state["last_value"] + (r["seqincrement"] if state["is_called"] else 0)
        generated = (conn.execute("SELECT nextval(%s::regclass) AS value",
                     (r["seq_schema"] + "." + r["seq_name"],)).fetchone()["value"] if advance else expected)
        results[r["table_name"] + "." + r["column_name"]] = {
            "owned": r["deptype"] in ("a", "i"), "associated": association == r["oid"],
            "next_value_safe": (generated == expected and generated > maximum and generated <= r["seqmax"]
                                and r["seqincrement"] > 0 and not r["seqcycle"])}
    return {"status": "passed" if results and expected_columns == owned_columns
            and all(all(r.values()) for r in results.values()) else "failed",
            "all_generated_columns_accounted_for": expected_columns == owned_columns,
            "sequences": results, "scope": "restored disposable database only" if advance else "read-only projected next values"}
