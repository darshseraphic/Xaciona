"""Maintenance configuration must fail closed and leave normal operation unchanged."""
from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from app.maintenance import maintenance_active


def test_marker_blocks_and_removal_reopens_http(tmp_path, monkeypatch):
    from app.main import app

    marker = tmp_path / "maintenance"
    monkeypatch.setenv("XACIONA_MAINTENANCE_FILE", str(marker))
    client = TestClient(app)
    assert client.get("/healthz").status_code == 200
    marker.touch()
    response = client.get("/healthz")
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "60"
    marker.unlink()
    assert client.get("/healthz").status_code == 200
    client.close()


def test_invalid_marker_configuration_blocks(monkeypatch, tmp_path):
    monkeypatch.setenv("XACIONA_MAINTENANCE_FILE", "relative-marker")
    assert maintenance_active()
    monkeypatch.setenv("XACIONA_MAINTENANCE_FILE", str(tmp_path / "missing" / "marker"))
    assert maintenance_active()
    monkeypatch.delenv("XACIONA_MAINTENANCE_FILE")
    assert not maintenance_active()


def test_existing_websocket_closes_when_maintenance_starts(admin, tmp_path, monkeypatch):
    marker = tmp_path / "maintenance"
    monkeypatch.setenv("XACIONA_MAINTENANCE_FILE", str(marker))
    with admin.websocket_connect("/ws") as socket:
        marker.touch()
        socket.send_json({"type": "ping"})
        with pytest.raises(WebSocketDisconnect) as closed:
            for _ in range(20):
                socket.receive_json()
        assert closed.value.code == 1013


def test_maintenance_startup_does_not_initialize_database(tmp_path, monkeypatch):
    from app import main as core
    marker = tmp_path / "maintenance"
    marker.touch()
    monkeypatch.setenv("XACIONA_MAINTENANCE_FILE", str(marker))
    def forbidden():
        raise AssertionError("Database initialization must be deferred")
    monkeypatch.setattr(core, "initialize_database", forbidden)
    with TestClient(core.app) as client:
        assert client.get("/healthz").status_code == 503
        marker.unlink()
        assert client.get("/healthz").status_code == 503
