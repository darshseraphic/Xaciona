"""Small SQL helpers that keep dynamic identifiers inside explicit allowlists."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .database.contracts import DatabaseConnection

UPDATE_COLUMNS = {
    "users": frozenset({
        "display_name", "bio", "username", "username_updated_at", "avatar_mime", "avatar_blob",
    }),
    "user_settings": frozenset({
        "show_activity", "avatar_visibility", "about_visibility", "activity_visibility",
        "default_disappearing_seconds",
    }),
}
WHERE_COLUMNS = {
    "users": frozenset({"id"}),
    "user_settings": frozenset({"user_id"}),
}


def update_allowlisted_row(
    connection: DatabaseConnection,
    table: str,
    values: Mapping[str, Any],
    *,
    where_column: str,
    where_value: Any,
) -> int:
    """Update an allowlisted set of columns using bound values.

    SQL identifiers cannot be bound as parameters, so table, key and field names
    are validated against immutable application-owned allowlists before being
    interpolated. All user-provided data remains a bound parameter.
    """
    allowed_columns = UPDATE_COLUMNS.get(table)
    allowed_keys = WHERE_COLUMNS.get(table)
    if allowed_columns is None or allowed_keys is None or where_column not in allowed_keys:
        raise ValueError("Unsupported SQL update target")
    if not values:
        return 0
    if any(column not in allowed_columns for column in values):
        raise ValueError("Unsupported SQL update column")
    assignments = ", ".join(f"{column}=?" for column in values)
    parameters = (*values.values(), where_value)
    statement = "UPDATE " + table + " SET " + assignments + " WHERE " + where_column + "=?"
    cursor = connection.execute(statement, parameters)
    return int(cursor.rowcount or 0)
