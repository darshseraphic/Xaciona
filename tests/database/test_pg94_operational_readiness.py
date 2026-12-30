from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.database import pg94_operational_readiness as pg94


def _settings(**overrides):
    values = {
        "backend": "postgresql",
        "postgres_host": "127.0.0.1",
        "postgres_port": 5432,
        "postgres_database": "xaciona_pg42_test",
        "postgres_user": "xaciona_app",
        "postgres_password": "not-for-reporting",
        "postgres_ssl_mode": "prefer",
        "postgres_pool_min_size": 2,
        "postgres_pool_max_size": 10,
        "data_dir": Path("data"),
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_pg94_target_requires_local_postgresql_test_database_and_app_role():
    pg94.validate_target(_settings(), 2)
    with pytest.raises(pg94.PG94Error):
        pg94.validate_target(_settings(backend="sqlite"), 1)
    with pytest.raises(pg94.PG94Error):
        pg94.validate_target(_settings(postgres_host="db.example.net"), 1)
    with pytest.raises(pg94.PG94Error):
        pg94.validate_target(_settings(postgres_database="xaciona_production"), 1)
    with pytest.raises(pg94.PG94Error):
        pg94.validate_target(_settings(postgres_user="postgres"), 1)


@pytest.mark.parametrize("processes", [0, -1, True, 1.5])
def test_pg94_target_rejects_invalid_process_count(processes):
    with pytest.raises(pg94.PG94Error):
        pg94.validate_target(_settings(), processes)


def test_pg94_connection_budget_calculates_reserved_headroom():
    result = pg94.calculate_connection_budget(
        max_connections=100,
        superuser_reserved=3,
        reserved=3,
        cluster_connections=12,
        app_connections=5,
        pool_max_size=10,
        application_processes=2,
    )
    assert result["theoretical_application_pool_budget"] == 20
    assert result["observed_non_app_connections"] == 7
    assert result["projected_connections_including_non_app"] == 27
    assert result["headroom_after_reserved_slots_and_pool_budget"] == 67
    assert result["budget_fits_server_limit"] is True


def test_pg94_connection_budget_flags_overcommit_and_rejects_booleans():
    result = pg94.calculate_connection_budget(
        max_connections=30,
        superuser_reserved=3,
        reserved=3,
        cluster_connections=8,
        app_connections=4,
        pool_max_size=20,
        application_processes=2,
    )
    assert result["budget_fits_server_limit"] is False
    with pytest.raises(ValueError):
        pg94.calculate_connection_budget(
            max_connections=True, superuser_reserved=0, reserved=0,
            cluster_connections=0, app_connections=0, pool_max_size=1,
            application_processes=1,
        )


def test_pg94_role_security_accepts_least_privilege_role_layout():
    row = (True, False, False, False, False, False, False, 0,
           False, True, False, False, True, 0)
    result = pg94.evaluate_role_security(row)
    assert result["passed"] is True
    assert result["xaciona_schema_owned_by_xaciona_owner"] is True
    assert result["xaciona_app_direct_role_memberships"] == 0


@pytest.mark.parametrize("index,bad_value", [
    (1, True),   # superuser
    (2, True),   # createdb
    (3, True),   # createrole
    (4, True),   # replication
    (5, True),   # bypass RLS
    (6, True),   # inherit
    (7, 1),      # role memberships
    (8, True),   # owner can log in
    (9, False),  # migrator cannot log in
    (10, True),  # app is member of owner
    (11, True),  # app is member of migrator
    (12, False), # schema not owned by owner
    (13, 1),     # non-owner object exists
])
def test_pg94_role_security_rejects_privilege_or_ownership_drift(index, bad_value):
    row = [True, False, False, False, False, False, False, 0,
           False, True, False, False, True, 0]
    row[index] = bad_value
    assert pg94.evaluate_role_security(tuple(row))["passed"] is False


class _Cursor:
    def __init__(self, row=None):
        self._row = row

    def fetchone(self):
        return self._row


class _ReadOnlyConnection:
    def __init__(self, rows=None):
        self.statements = []
        self.rows = list(rows or [])

    def execute(self, statement, params=None):
        self.statements.append(statement)
        lowered = statement.strip().lower()
        if lowered == "show transaction_read_only":
            return _Cursor(("on",))
        if lowered.startswith("set transaction read only"):
            return _Cursor(None)
        if self.rows:
            return _Cursor(self.rows.pop(0))
        raise AssertionError(f"Unexpected SQL in unit test: {statement}")


def test_pg94_read_only_confirmation_sets_and_checks_transaction_mode():
    connection = _ReadOnlyConnection()
    pg94._read_only_confirm(connection)
    assert connection.statements == ["SET TRANSACTION READ ONLY", "SHOW transaction_read_only"]


def test_pg94_read_only_confirmation_fails_closed():
    class BadConnection(_ReadOnlyConnection):
        def execute(self, statement, params=None):
            self.statements.append(statement)
            if statement.lower().startswith("show"):
                return _Cursor(("off",))
            return _Cursor(None)

    with pytest.raises(pg94.PG94Error):
        pg94._read_only_confirm(BadConnection())


def test_pg94_disk_snapshot_reports_capacity_without_disclosing_paths(tmp_path):
    result = pg94._disk_snapshot("backup_workspace", tmp_path)
    encoded = json.dumps(result)
    assert result["available"] is True
    assert result["total_bytes"] > 0
    assert str(tmp_path) not in encoded
    assert result["measurement_path_exactly_reported"] is False


def test_pg94_disk_snapshot_handles_unavailable_directory(tmp_path):
    missing = tmp_path / "does-not-exist" / "nested"
    result = pg94._disk_snapshot("postgresql_data", missing)
    assert result["label"] == "postgresql_data"
    assert result["available"] is True  # measures nearest existing ancestor
    assert str(missing) not in json.dumps(result)


def test_pg94_disk_snapshot_rejects_symlink(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is not permitted on this Windows account")
    result = pg94._disk_snapshot("backup_workspace", link)
    assert result["available"] is False
    assert result["reason"] == "reparse_or_symlink_path_rejected"


def _passed_pg93_report(database="xaciona_pg42_test"):
    return {
        "phase": "PG-9.3",
        "status": "passed",
        "source_database": database,
        "safety": {
            "source_database_modified": False,
            "source_files_modified": False,
            "source_key_files_modified": False,
            "sqlite_source_modified": False,
            "production_cutover_authorized": False,
        },
        "cleanup": {
            "restore_database_removed": True,
            "temporary_backup_and_key_bundle_removed": True,
        },
        "database_restore": {"status": "passed", "audit_chain_status": "verified"},
        "durable_data_copy": {"matches": True},
        "file_payload_references": {
            "status": "passed",
            "exclusion_identity_independently_verified": True,
            "unclassified_missing_payload_count": 0,
        },
        "controlled_restart_recovery_drill": {"status": "passed"},
    }


def _write_pg93_report(tmp_path, mutate=None, restart_mutate=None):
    restart_path = tmp_path / "restart-drill.json"
    restart_data = {
        "phase": "PG-9.3",
        "mode": "controlled_restart_recovery_drill",
        "status": "passed",
        "target": {"database": "xaciona_pg42_test"},
        "checks": {
            "application_pool_reconnected_after_restart": True,
            "postgresql_accepted_after_restart": True,
            "read_query_succeeded_after_restart": True,
            "no_unexpected_application_row_writes": True,
        },
        "comparison": {"table_count_snapshot_unchanged": True},
        "safety": {
            "database_writes_performed_by_tool": False,
            "service_restart_performed_by_tool": False,
            "production_cutover_authorized": False,
        },
    }
    if restart_mutate:
        restart_mutate(restart_data)
    restart_path.write_text(json.dumps(restart_data), encoding="utf-8")
    data = _passed_pg93_report()
    data["controlled_restart_recovery_drill"]["report"] = str(restart_path)
    if mutate:
        mutate(data)
    report = tmp_path / "pg93.json"
    report.write_text(json.dumps(data), encoding="utf-8")
    return report


def test_pg94_recovery_evidence_accepts_matching_passed_pg93_report(tmp_path):
    report = _write_pg93_report(tmp_path)
    result = pg94._read_pg93_evidence(report, "xaciona_pg42_test")
    assert result["passed"] is True
    assert result["restart_attestation_passed"] is True
    assert result["cleanup_verified"] is True


@pytest.mark.parametrize("mutate", [
    lambda data: data.update(status="review_required"),
    lambda data: data.update(source_database="xaciona_pg99_test"),
    lambda data: data["safety"].update(source_database_modified=True),
    lambda data: data["safety"].update(production_cutover_authorized=True),
    lambda data: data["cleanup"].update(restore_database_removed=False),
    lambda data: data["controlled_restart_recovery_drill"].update(status="not_performed"),
    lambda data: data["file_payload_references"].update(unclassified_missing_payload_count=1),
])
def test_pg94_recovery_evidence_rejects_unaccepted_or_unsafe_pg93_report(tmp_path, mutate):
    report = _write_pg93_report(tmp_path, mutate=mutate)
    assert pg94._read_pg93_evidence(report, "xaciona_pg42_test")["passed"] is False


def test_pg94_recovery_evidence_rejects_restart_report_that_performed_writes(tmp_path):
    report = _write_pg93_report(
        tmp_path,
        restart_mutate=lambda data: data["safety"].update(database_writes_performed_by_tool=True),
    )
    result = pg94._read_pg93_evidence(report, "xaciona_pg42_test")
    assert result["passed"] is False
    assert result["restart_attestation_passed"] is False


def test_pg94_pool_diagnostics_allowlist_removes_secrets_and_sql():
    diagnostics = {
        "pool_initialized": True,
        "pool_open": True,
        "pool_stats_available": True,
        "configuration": {
            "maximum_size": 10,
            "minimum_size": 2,
            "checkout_connection_check_enabled": True,
            "background_reconnection_enabled": True,
            "password": "do-not-report",
            "connection_string": "postgres://secret",
        },
        "pool_stats": {"pool_size": 3, "pool_available": 2, "secret": "bad"},
        "application_metrics": {
            "queries": {"count": 10, "failures": 1, "last_sql": "SELECT secret"},
        },
        "recovery": {"reconnect_failure_events": 2, "last_reconnect_failure_utc": "private"},
        "dsn": "postgres://user:password@localhost/db",
    }
    safe = pg94._safe_pool_diagnostics(diagnostics)
    encoded = json.dumps(safe)
    assert "do-not-report" not in encoded
    assert "postgres://" not in encoded
    assert "SELECT secret" not in encoded
    assert "last_reconnect_failure_utc" not in encoded
    assert safe["pool_stats"]["pool_size"] == 3


class _SnapshotConnection:
    def __init__(self):
        self.statements = []
        self._rows = [
            ("xaciona_pg42_test", "xaciona_app", "18.0", 180000, 100, 3, 3, "on", False),
            (True, "TLSv1.3", "TLS_AES_256_GCM_SHA384"),
            (12, 10, 5, 1, 8, 0, 0, 0),
            (0,),
            (0, 4096, 200, 1),
            (1048576,),
            (True, False, False, False, False, False, False, 0,
             False, True, False, False, True, 0),
            ("replica", "off", 0),
        ]

    def execute(self, statement, params=None):
        self.statements.append(statement)
        lowered = statement.strip().lower()
        if lowered.startswith("set transaction read only"):
            return _Cursor()
        if lowered.startswith("show transaction_read_only"):
            return _Cursor(("on",))
        if "pg_stat_ssl" in lowered:
            row = self._rows[1]
        elif "pg_stat_activity" in lowered:
            if "pg_locks" in lowered:
                row = self._rows[3]
            else:
                row = self._rows[2]
        elif "pg_stat_database" in lowered:
            row = self._rows[4]
        elif "pg_database_size" in lowered:
            row = self._rows[5]
        elif "pg_roles" in lowered:
            row = self._rows[6]
        elif "wal_level" in lowered:
            row = self._rows[7]
        elif "current_database()" in lowered:
            row = self._rows[0]
        else:
            raise AssertionError(f"Unexpected inventory query: {statement}")
        return _Cursor(row)


class _FakeBackend:
    def __init__(self, settings):
        self.settings = settings
        self.connection = _SnapshotConnection()
        self.closed = False

    def check_pool_connections(self):
        return True

    def health_check(self):
        return True

    @contextmanager
    def transaction(self):
        yield self.connection

    def pool_diagnostics(self):
        return {
            "pool_initialized": True,
            "pool_open": True,
            "pool_stats_available": True,
            "configuration": {
                "minimum_size": 2,
                "maximum_size": 10,
                "checkout_connection_check_enabled": True,
                "background_reconnection_enabled": True,
            },
            "pool_stats": {"pool_size": 5, "pool_available": 4},
            "application_metrics": {},
            "recovery": {"reconnect_failure_events": 0},
        }

    def close(self):
        self.closed = True


def test_pg94_inventory_completes_read_only_and_sanitizes_report(tmp_path, monkeypatch):
    settings = _settings(data_dir=tmp_path)
    backend = _FakeBackend(settings)
    monkeypatch.setattr(pg94, "load_database_settings", lambda: settings)
    monkeypatch.setattr(pg94, "PostgreSQLBackend", lambda _settings: backend)
    pg93 = _write_pg93_report(tmp_path)
    report_path = tmp_path / "pg94.json"

    result = pg94.run_inventory(
        report_path=report_path,
        application_processes=2,
        pg_data_directory=tmp_path,
        backup_workspace=tmp_path,
        pg93_recovery_report=pg93,
        credential_store_verified=True,
        service_status="Running",
        service_start_mode="automatic",
        service_account_class="network_service",
    )

    assert result["status"] == "inventory_complete"
    assert result["safety"]["transactions_confirmed_read_only"] is True
    assert result["safety"]["application_data_writes_performed"] is False
    assert result["checks"]["role_separation"] is True
    assert result["checks"]["connection_budget_fits"] is True
    assert result["pg93_recovery_evidence"]["passed"] is True
    assert backend.closed is True
    assert any(s.lower().startswith("set transaction read only") for s in backend.connection.statements)
    report_text = report_path.read_text(encoding="utf-8")
    assert "not-for-reporting" not in report_text
    assert "not-for-reporting" not in report_text and "postgres://" not in report_text


def test_pg94_inventory_fails_closed_when_role_layout_is_unsafe(tmp_path, monkeypatch):
    settings = _settings(data_dir=tmp_path)
    backend = _FakeBackend(settings)
    # Schema owner is the wrong role: owner login is allowed.
    backend.connection._rows[6] = (True, False, False, False, False, False, False, 0,
                                   True, True, False, False, True, 0)
    monkeypatch.setattr(pg94, "load_database_settings", lambda: settings)
    monkeypatch.setattr(pg94, "PostgreSQLBackend", lambda _settings: backend)
    pg93 = _write_pg93_report(tmp_path)

    result = pg94.run_inventory(
        report_path=tmp_path / "pg94.json",
        application_processes=1,
        pg_data_directory=tmp_path,
        backup_workspace=tmp_path,
        pg93_recovery_report=pg93,
        credential_store_verified=True,
        service_status="Running",
        service_start_mode="automatic",
        service_account_class="network_service",
    )
    assert result["status"] == "review_required"
    assert result["checks"]["role_separation"] is False


def test_pg94_inventory_requires_all_three_storage_locations_to_be_measured(tmp_path, monkeypatch):
    settings = _settings(data_dir=tmp_path)
    backend = _FakeBackend(settings)
    monkeypatch.setattr(pg94, "load_database_settings", lambda: settings)
    monkeypatch.setattr(pg94, "PostgreSQLBackend", lambda _settings: backend)
    pg93 = _write_pg93_report(tmp_path)

    result = pg94.run_inventory(
        report_path=tmp_path / "pg94.json",
        application_processes=1,
        pg_data_directory=None,
        backup_workspace=tmp_path,
        pg93_recovery_report=pg93,
        credential_store_verified=True,
        service_status="Running",
        service_start_mode="automatic",
        service_account_class="network_service",
    )

    assert result["status"] == "review_required"
    assert result["checks"]["storage_capacity_measured"] is False
    assert [item["available"] for item in result["storage_volumes"]] == [False, True, True]


def test_pg94_windows_runner_is_read_only_and_does_not_restart_service():
    root = Path(__file__).resolve().parents[2]
    runner = root / "scripts" / "database" / "windows" / "PG94-Run-OperationalReadiness.ps1"
    source = runner.read_text(encoding="utf-8")
    assert "Get-XacionaProtectedCredential" in source
    assert "PG93-recovery-*.json" in source
    assert "pg94_operational_readiness.py" in source
    assert "Restart-Service" not in source
    assert "XacionaPostgreSQL18" in source
    assert "^XacionaPostgreSQL[0-9]{2}$" in source
    assert "^postgresql-x64-[0-9]{2}$" in source
    assert "pg_ctl|postgres" in source
    assert "Stop-Service" not in source
    assert "Start-Service" not in source
    assert "ALTER ROLE" not in source
    assert "Set-ExecutionPolicy" not in source
