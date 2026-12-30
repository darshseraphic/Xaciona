from types import SimpleNamespace

import pytest

from app import server_monitor as monitor


def fake_psutil(swap):
    process = SimpleNamespace(memory_info=lambda: SimpleNamespace(rss=42), cpu_percent=lambda **_: 3)
    return SimpleNamespace(
        cpu_percent=lambda **_: 12, virtual_memory=lambda: SimpleNamespace(total=100, used=60, available=40, percent=60),
        swap_memory=swap, Process=lambda _: process,
        net_io_counters=lambda: SimpleNamespace(bytes_sent=10, bytes_recv=20),
    )


def fail(error):
    def raise_error():
        raise error
    return raise_error


def test_swap_success_and_real_zero_are_preserved(monkeypatch):
    monkeypatch.setattr(monitor, "psutil", fake_psutil(lambda: SimpleNamespace(total=0, used=0, percent=0)))
    monkeypatch.setattr(monitor, "_gpu_snapshot", lambda: {"available": False})
    result = monitor._server_monitor_snapshot()
    assert result["swap_available"] is True
    assert result["swap_total_bytes"] == result["swap_used_bytes"] == result["swap_percent"] == 0


@pytest.mark.parametrize("error", [OSError("unavailable"), NotImplementedError(), RuntimeError("PdhAddEnglishCounterW failed. Performance counters may be disabled.")])
def test_unavailable_swap_preserves_other_metrics(monkeypatch, error):
    monkeypatch.setattr(monitor, "psutil", fake_psutil(fail(error)))
    monkeypatch.setattr(monitor, "_gpu_snapshot", lambda: {"available": False})
    result = monitor._server_monitor_snapshot()
    assert result["available"] and not result["swap_available"]
    assert all(result[key] is None for key in ("swap_total_bytes", "swap_used_bytes", "swap_percent"))
    assert (result["cpu_percent"], result["ram_percent"], result["process_memory_bytes"]) == (12, 60, 42)
    assert result["network_rx_total_bytes"] == 20 and result["gpu"] == {"available": False}


def test_unrelated_swap_exception_is_not_suppressed(monkeypatch):
    monkeypatch.setattr(monitor, "psutil", fake_psutil(fail(RuntimeError("unexpected bug"))))
    with pytest.raises(RuntimeError, match="unexpected bug"):
        monitor._server_monitor_snapshot()


def test_admin_dashboard_and_metrics_work_without_swap(admin, monkeypatch):
    monkeypatch.setattr(monitor.psutil, "swap_memory", fail(OSError("unavailable")))
    for endpoint in ("/api/admin/server/dashboard", "/api/admin/server/metrics"):
        response = admin.get(endpoint)
        assert response.status_code == 200
        snapshot = response.json()["monitor"]
        assert snapshot["available"] and snapshot["swap_available"] is False
        assert snapshot["swap_percent"] is None and "ram_percent" in snapshot
