from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from scripts.database.pg92_prepare_runtime_clone import (
    EXPECTED_NAMES,
    EXPECTED_VERSIONS,
    PG92PreparationError,
    validate_migration_registry,
    validate_pg92_starting_baseline,
    validate_pg92_result,
    validate_runtime_target,
)


@dataclass(frozen=True)
class Migration:
    version: str
    name: str
    checksum: str
    transactional: bool = True


def _registry():
    return [
        Migration(version, EXPECTED_NAMES[version], ("a" if index % 2 else "b") * 64)
        for index, version in enumerate(EXPECTED_VERSIONS)
    ]


def _status(applied, pending, current, up_to_date):
    return SimpleNamespace(
        applied=tuple(applied),
        pending=tuple(pending),
        current_version=current,
        is_up_to_date=up_to_date,
    )


def test_pg92_target_accepts_only_generated_loopback_runtime_database():
    validate_runtime_target("xaciona_pg92_runtime_012345abcdef_test", "127.0.0.1", 5432, "xaciona_migrator")
    validate_runtime_target("xaciona_pg92_runtime_012345abcdef_test", "localhost", 5432, "xaciona_migrator")


@pytest.mark.parametrize(
    "database,host,port,user",
    [
        ("xaciona_pg42_test", "127.0.0.1", 5432, "xaciona_migrator"),
        ("xaciona_pg92_runtime_012345abcdef_test", "192.0.2.10", 5432, "xaciona_migrator"),
        ("xaciona_pg92_runtime_012345abcdef_test", "127.0.0.1", 5433, "xaciona_migrator"),
        ("xaciona_pg92_runtime_012345abcdef_test", "127.0.0.1", 5432, "postgres"),
        ("xaciona_pg92_runtime_not-a-runid_test", "127.0.0.1", 5432, "xaciona_migrator"),
    ],
)
def test_pg92_target_rejects_non_disposable_or_privileged_target(database, host, port, user):
    with pytest.raises(PG92PreparationError):
        validate_runtime_target(database, host, port, user)


def test_pg92_registry_requires_exact_ordered_versions_names_and_sha256():
    records = validate_migration_registry(_registry())
    assert [record["version"] for record in records] == list(EXPECTED_VERSIONS)
    assert [record["name"] for record in records] == [EXPECTED_NAMES[v] for v in EXPECTED_VERSIONS]


def test_pg92_registry_rejects_future_migration_until_explicitly_reviewed():
    registry = _registry() + [Migration("0008", "unreviewed_future_migration", "c" * 64)]
    with pytest.raises(PG92PreparationError, match="reviewed PG-9.2 sequence"):
        validate_migration_registry(registry)


def test_pg92_registry_rejects_non_transactional_migration():
    registry = _registry()
    registry[5] = Migration("0006", EXPECTED_NAMES["0006"], "a" * 64, transactional=False)
    with pytest.raises(PG92PreparationError, match="not transactional"):
        validate_migration_registry(registry)


def test_pg92_registry_rejects_changed_name_or_invalid_checksum():
    registry = _registry()
    registry[5] = Migration("0006", "renamed_migration", "a" * 64)
    with pytest.raises(PG92PreparationError, match="unexpected registered name"):
        validate_migration_registry(registry)

    registry = _registry()
    registry[6] = Migration("0007", EXPECTED_NAMES["0007"], "not-a-checksum")
    with pytest.raises(PG92PreparationError, match="invalid SHA-256"):
        validate_migration_registry(registry)


def test_pg92_requires_exact_0006_starting_baseline():
    applied = [SimpleNamespace(version=version) for version in EXPECTED_VERSIONS[:6]]
    pending = [SimpleNamespace(version=version) for version in EXPECTED_VERSIONS[6:]]
    validate_pg92_starting_baseline(_status(applied, pending, "0006", False))


def test_pg92_starting_baseline_rejects_0005_or_already_applied_0007():
    applied = [SimpleNamespace(version=version) for version in EXPECTED_VERSIONS[:7]]
    pending = [SimpleNamespace(version="0008")]
    with pytest.raises(PG92PreparationError, match="must begin at migration 0006"):
        validate_pg92_starting_baseline(_status(applied, pending, "0007", False))

    applied = [SimpleNamespace(version=version) for version in EXPECTED_VERSIONS[:5]]
    pending = [SimpleNamespace(version=version) for version in EXPECTED_VERSIONS[5:]]
    with pytest.raises(PG92PreparationError, match="must begin at migration 0006"):
        validate_pg92_starting_baseline(_status(applied, pending, "0005", False))


def test_pg92_rejects_stale_0005_snapshot():
    applied = [SimpleNamespace(version=version) for version in EXPECTED_VERSIONS[:5]]
    pending = [SimpleNamespace(version=version) for version in EXPECTED_VERSIONS[5:]]
    with pytest.raises(PG92PreparationError, match="must begin at migration 0006"):
        validate_pg92_starting_baseline(_status(applied, pending, "0005", False))


def test_pg92_completed_status_requires_all_eight_migrations_and_no_pending():
    applied = [
        SimpleNamespace(
            version=version,
            name=EXPECTED_NAMES[version],
            checksum=("a" if index % 2 else "b") * 64,
        )
        for index, version in enumerate(EXPECTED_VERSIONS)
    ]
    validate_pg92_result(_status(applied, [], "0008", True))


def test_pg92_completed_status_rejects_pending_or_unexpected_ledger():
    applied = [
        SimpleNamespace(version=version, name=EXPECTED_NAMES[version], checksum="a" * 64)
        for version in EXPECTED_VERSIONS[:6]
    ]
    pending = [SimpleNamespace(version="0007")]
    with pytest.raises(PG92PreparationError, match="did not reach migration 0008"):
        validate_pg92_result(_status(applied, pending, "0006", False))


def test_actual_registry_uses_canonical_checksum_for_optional_checksum():
    from app.database.backends.postgresql_migrations import (
        POSTGRESQL_MIGRATIONS,
        _postgresql_migration_checksum,
    )

    records = validate_migration_registry(POSTGRESQL_MIGRATIONS)

    assert [record["version"] for record in records] == [
        "0001", "0002", "0003", "0004", "0005", "0006", "0007", "0008"
    ]

    migration_0002 = next(
        item for item in POSTGRESQL_MIGRATIONS
        if item.version == "0002"
    )

    assert migration_0002.checksum is None

    assert records[1]["checksum"] == _postgresql_migration_checksum(
        migration_0002
    )

    assert records[1]["checksum"] == (
        "e3c33b21ae2dfff7f3b82567f308ee0bd6134bc7222e175ca42c80d350e0d93e"
    )

    migration_0007 = next(
        item for item in POSTGRESQL_MIGRATIONS
        if item.version == "0007"
    )

    assert records[6]["checksum"] == (
        "1b11025210e047e02a50c8192e4211f3ce2ca593720979b72a5e15ebc74ef161"
    )

    assert migration_0007.transactional is True

    migration_0008 = next(
        item for item in POSTGRESQL_MIGRATIONS
        if item.version == "0008"
    )
    assert migration_0008.name == "pg92_scoped_member_account_cleanup"
    assert migration_0008.transactional is True
    assert records[7]["checksum"] == _postgresql_migration_checksum(migration_0008)
