"""SQL compatibility translation used by XACIONA's PostgreSQL adapter.

The lexer is intentionally narrow: it translates the SQLite SQL constructs
inventoried in the application while leaving quoted literals, identifiers,
comments, and PostgreSQL dollar-quoted bodies untouched.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from ..contracts import DatabaseBatch, DatabaseParameters
from ..errors import DatabaseProgrammingError

_NAMED_PLACEHOLDER_RE = re.compile(r"%\([A-Za-z_][A-Za-z0-9_]*\)s")
# XACIONA's two-int advisory lock key. BEGIN IMMEDIATE in SQLite reserved the
# database writer slot before a sensitive read/modify/write flow. PostgreSQL
# uses a transaction-scoped advisory lock for those same explicitly marked
# flows; ordinary PostgreSQL row locks/constraints remain in force elsewhere.
_IMMEDIATE_LOCK_SQL = "SELECT pg_advisory_xact_lock(1480667977, 1330538832)"
_ASCII_UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_ASCII_LOWER = "abcdefghijklmnopqrstuvwxyz"

_BEGIN_IMMEDIATE_RE = re.compile(r"^\s*BEGIN\s+IMMEDIATE\s*;?\s*$", re.IGNORECASE)
_INSERT_OR_IGNORE_RE = re.compile(r"^(\s*)INSERT\s+OR\s+IGNORE\s+INTO\b", re.IGNORECASE)
_INSERT_OR_REPLACE_RE = re.compile(r"^\s*INSERT\s+OR\s+REPLACE\s+INTO\b", re.IGNORECASE)
_INSERT_RETURNING_ID_RE = re.compile(r"^\s*INSERT\b[\s\S]*?\bRETURNING\s+id\s*;?\s*$", re.IGNORECASE)
_COLUMN_NOCASE_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])(?P<column>(?:[A-Za-z_][A-Za-z0-9_]*\.)?[A-Za-z_][A-Za-z0-9_]*)\s+COLLATE\s+NOCASE\b"
)


def _is_insert_returning_id(sql: str) -> bool:
    return bool(_INSERT_RETURNING_ID_RE.match(sql))


def _translate_nocase(sql: str) -> str:
    """Rewrite SQLite NOCASE sort semantics outside literals and comments.

    SQLite NOCASE folds ASCII letters only. translate() preserves that
    ASCII-only behavior for display-name/group-name sort keys. Username
    comparisons are expressed explicitly as lower(username)=lower(?) at their
    application call sites, avoiding unsafe rewrites of UPDATE assignments or
    names such as message_deleted_by_username.
    """
    output: list[str] = []
    index = 0
    state = "normal"
    block_depth = 0
    dollar_delimiter = ""
    while index < len(sql):
        char = sql[index]
        next_char = sql[index + 1] if index + 1 < len(sql) else ""

        if state == "normal":
            if char == "'":
                output.append(char); index += 1; state = "single_quote"; continue
            if char == '"':
                output.append(char); index += 1; state = "double_quote"; continue
            if char == "-" and next_char == "-":
                output.append("--"); index += 2; state = "line_comment"; continue
            if char == "/" and next_char == "*":
                output.append("/*"); index += 2; state = "block_comment"; block_depth = 1; continue
            if char == "$":
                match = re.match(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$", sql[index:])
                if match:
                    dollar_delimiter = match.group(0)
                    output.append(dollar_delimiter)
                    index += len(dollar_delimiter)
                    state = "dollar_quote"
                    continue

            match = _COLUMN_NOCASE_RE.match(sql, index)
            if match:
                column = match.group("column")
                output.append(
                    f"translate({column}, '{_ASCII_UPPER}', '{_ASCII_LOWER}') COLLATE \"C\""
                )
                index = match.end()
                continue
            output.append(char)
            index += 1
            continue

        if state == "single_quote":
            if char == "'" and next_char == "'":
                output.append("''"); index += 2; continue
            output.append(char); index += 1
            if char == "'":
                state = "normal"
            continue
        if state == "double_quote":
            if char == '"' and next_char == '"':
                output.append('""'); index += 2; continue
            output.append(char); index += 1
            if char == '"':
                state = "normal"
            continue
        if state == "line_comment":
            output.append(char); index += 1
            if char in "\r\n":
                state = "normal"
            continue
        if state == "block_comment":
            if char == "/" and next_char == "*":
                output.append("/*"); index += 2; block_depth += 1; continue
            if char == "*" and next_char == "/":
                output.append("*/"); index += 2; block_depth -= 1
                if block_depth == 0:
                    state = "normal"
                continue
            output.append(char); index += 1; continue
        if state == "dollar_quote":
            if sql.startswith(dollar_delimiter, index):
                output.append(dollar_delimiter)
                index += len(dollar_delimiter)
                state = "normal"
                continue
            output.append(char); index += 1; continue

    return "".join(output)


def _translate_sqlite_compatibility(sql: str) -> str:
    """Translate only XACIONA's inventoried SQLite runtime SQL forms.

    LIKE is deliberately left as LIKE. Audit search uses an explicit ASCII
    translate() expression on PostgreSQL to preserve SQLite's ASCII-only LIKE
    case folding; MIME comparisons already lowercase their values. INSERT OR
    REPLACE is rejected because SQLite's delete-then-insert semantics are not
    equivalent to PostgreSQL UPSERT and can trigger different cascades.
    """
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError("SQL statement must be a non-empty string")
    if _BEGIN_IMMEDIATE_RE.fullmatch(sql):
        return _IMMEDIATE_LOCK_SQL
    if _INSERT_OR_REPLACE_RE.match(sql):
        raise DatabaseProgrammingError(
            "INSERT OR REPLACE is not portable and has no safe automatic PostgreSQL equivalent. "
            "Use an explicit ON CONFLICT DO UPDATE statement with its intended key and update columns."
        )

    ignore_match = _INSERT_OR_IGNORE_RE.match(sql)
    translated = _translate_nocase(sql)
    if ignore_match:
        translated = _INSERT_OR_IGNORE_RE.sub(r"\1INSERT INTO", translated, count=1)
        if "ON CONFLICT" not in translated.upper():
            stripped = translated.rstrip()
            if stripped.endswith(";"):
                translated = stripped[:-1].rstrip() + " ON CONFLICT DO NOTHING;"
            else:
                translated = stripped + " ON CONFLICT DO NOTHING"
    return translated


def _translate_query(
    sql: str,
    parameters: DatabaseParameters,
) -> tuple[str, Any]:
    """Translate positional ``?`` binds to Psycopg ``%s`` binds.

    Quoted strings/identifiers, comments and PostgreSQL dollar-quoted bodies
    are not treated as bind locations. ``??`` is an escape for a literal
    PostgreSQL question-mark operator. Literal percent signs are escaped for
    Psycopg's percent-style parameter parser.
    """
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError("SQL statement must be a non-empty string")

    if isinstance(parameters, Mapping):
        return _translate_named_query(sql, parameters)

    if isinstance(parameters, (str, bytes, bytearray)):
        raise TypeError("SQL parameters must be a sequence of values, not text")

    try:
        parameter_count = len(parameters)
    except TypeError as exc:
        raise TypeError("SQL execute parameters must be a sized sequence or mapping") from exc

    translated, placeholder_count = _scan_sql(
        sql,
        replace_qmarks=True,
        escape_percents=bool(parameter_count),
    )
    if placeholder_count != parameter_count:
        raise ValueError(
            f"SQL statement contains {placeholder_count} positional placeholders, "
            f"but {parameter_count} parameter values were supplied."
        )
    return translated, parameters if parameter_count else None


def _translate_many_query(sql: str) -> str:
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError("SQL statement must be a non-empty string")
    translated, _ = _scan_sql(sql, replace_qmarks=True)
    return translated


def _translate_named_query(sql: str, parameters: Mapping[str, Any]) -> tuple[str, Mapping[str, Any]]:
    """Retain Psycopg named binds while escaping literal percent signs."""
    translated, placeholder_count = _scan_sql(sql, replace_qmarks=True, preserve_named=True)
    if placeholder_count:
        raise ValueError("Use either positional qmark binds or named Psycopg binds, not both")
    # Psycopg performs the final named-key validation. Keeping that validation
    # at the driver boundary avoids mistaking %(name)s text inside SQL literals
    # or comments for a real bind location.
    return translated, parameters


def _scan_sql(
    sql: str,
    *,
    replace_qmarks: bool,
    preserve_named: bool = False,
    escape_percents: bool = True,
) -> tuple[str, int]:
    """Lex SQL sufficiently to avoid rewriting placeholders inside literals."""
    output: list[str] = []
    count = 0
    index = 0
    length = len(sql)
    state = "normal"
    block_depth = 0
    dollar_delimiter = ""
    escape_string = False

    while index < length:
        char = sql[index]
        next_char = sql[index + 1] if index + 1 < length else ""

        if state == "normal":
            if char == "-" and next_char == "-":
                output.append("--")
                index += 2
                state = "line_comment"
                continue
            if char == "/" and next_char == "*":
                output.append("/*")
                index += 2
                state = "block_comment"
                block_depth = 1
                continue
            if char == "'":
                escape_string = index > 0 and sql[index - 1] in "Ee" and (
                    index < 2 or not (sql[index - 2].isalnum() or sql[index - 2] == "_")
                )
                output.append(char)
                index += 1
                state = "single_quote"
                continue
            if char == '"':
                output.append(char)
                index += 1
                state = "double_quote"
                continue
            if char == "$":
                match = re.match(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$", sql[index:])
                if match:
                    dollar_delimiter = match.group(0)
                    output.append(dollar_delimiter)
                    index += len(dollar_delimiter)
                    state = "dollar_quote"
                    continue
            if char == "?" and replace_qmarks:
                if next_char == "?":
                    output.append("?")
                    index += 2
                    continue
                output.append("%s")
                count += 1
                index += 1
                continue
            if char == "%":
                if preserve_named and sql.startswith("%(", index):
                    named_match = _NAMED_PLACEHOLDER_RE.match(sql, index)
                    if named_match:
                        output.append(named_match.group(0))
                        index = named_match.end()
                        continue
                output.append("%%" if escape_percents else "%")
                index += 1
                continue
            output.append(char)
            index += 1
            continue

        if state == "single_quote":
            if char == "\\" and escape_string and next_char:
                escaped_next = "%%" if escape_percents and next_char == "%" else next_char
                output.append(char + escaped_next)
                index += 2
                continue
            if char == "'" and next_char == "'":
                output.append("''")
                index += 2
                continue
            output.append(("%%" if escape_percents else "%") if char == "%" else char)
            index += 1
            if char == "'":
                state = "normal"
            continue

        if state == "double_quote":
            if char == '"' and next_char == '"':
                output.append('""')
                index += 2
                continue
            output.append(("%%" if escape_percents else "%") if char == "%" else char)
            index += 1
            if char == '"':
                state = "normal"
            continue

        if state == "line_comment":
            output.append(("%%" if escape_percents else "%") if char == "%" else char)
            index += 1
            if char in "\r\n":
                state = "normal"
            continue

        if state == "block_comment":
            if char == "/" and next_char == "*":
                output.append("/*")
                index += 2
                block_depth += 1
                continue
            if char == "*" and next_char == "/":
                output.append("*/")
                index += 2
                block_depth -= 1
                if block_depth == 0:
                    state = "normal"
                continue
            output.append(("%%" if escape_percents else "%") if char == "%" else char)
            index += 1
            continue

        if state == "dollar_quote":
            if sql.startswith(dollar_delimiter, index):
                output.append(dollar_delimiter)
                index += len(dollar_delimiter)
                state = "normal"
                continue
            output.append(("%%" if escape_percents else "%") if char == "%" else char)
            index += 1
            continue

    return "".join(output), count


