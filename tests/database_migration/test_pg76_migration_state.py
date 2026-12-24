from __future__ import annotations

import pytest

from tools.database_migration.pg7_hardening import _accepted_migration_state


@pytest.mark.parametrize(
    ("current", "pending", "expected"),
    [
        ("0003", ["0004"], True),
        ("0002", ["0003", "0004"], True),
        ("0003", [], False),
        ("0002", ["0004"], False),
        ("0004", [], False),
        (None, ["0001", "0002", "0003", "0004"], False),
    ],
)
def test_pg76_accepted_migration_state_handles_list_pending_versions(
    current: str | None, pending: list[str], expected: bool
) -> None:
    assert _accepted_migration_state(current, pending) is expected
