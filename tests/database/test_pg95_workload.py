import asyncio

import pytest

from scripts.database.pg95_disposable import clean_environment
from scripts.database.pg95_workload import Measurements, run_workload


def test_reporting_does_not_create_errors():
    metrics = Measurements()
    metrics.record("history", .01)
    report = metrics.report()
    assert report["history"]["errors"] == 0
    assert report["history"]["p95_ms"] == 10
    assert not metrics.errors
    metrics.record("history", .02, failed=True)
    assert metrics.report()["history"]["errors"] == 1


def test_measurements_bound_samples():
    metrics = Measurements()
    for _ in range(20001):
        metrics.record("history", .01)
    assert metrics.report()["history"]["count"] == 20001
    assert metrics.report()["history"]["samples"] == 20000


def test_environment_drops_database_and_alert_configuration(monkeypatch):
    for name in ("PGHOST", "PGPASSWORD", "DATABASE_URL", "XACIONA_DB_PASSWORD",
                 "XACIONA_PG94_WARNING_WEBHOOK_URL", "HTTPS_PROXY"):
        monkeypatch.setenv(name, "synthetic-sentinel")
    clean = clean_environment()
    assert "synthetic-sentinel" not in clean.values()


@pytest.mark.parametrize("workers,seconds", [(1, 1), (17, 1), (2, 0), (2, 3601)])
def test_workload_rejects_unbounded_inputs(workers, seconds):
    with pytest.raises(ValueError):
        asyncio.run(run_workload(1, workers, seconds, "synthetic", "synthetic"))
