"""Exercise maintenance and shutdown on a fresh synthetic SQLite source only."""
import json
import os
from pathlib import Path
import sys


def main():
    root = Path(__file__).resolve().parents[2] / "artifacts"
    data = Path(os.environ["XACIONACHAT_DATA"]).resolve()
    marker, report = map(lambda p: Path(p).resolve(), sys.argv[1:])
    if (os.environ.get("XACIONA_DB_BACKEND") != "sqlite" or not data.is_relative_to(root)
            or not any(p.startswith("pg10-wp5-") for p in data.parts)
            or not marker.is_relative_to(root) or not report.is_relative_to(root)
            or marker.exists() or report.exists()):
        raise RuntimeError("Fresh synthetic source required")
    os.environ["XACIONA_MAINTENANCE_FILE"] = str(marker)
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as client:
        if client.get("/healthz").status_code != 200:
            raise RuntimeError("Source health failed")
        with marker.open("x", encoding="utf-8") as stream:
            stream.write("synthetic maintenance\n")
        if client.get("/healthz").status_code != 503:
            raise RuntimeError("Maintenance did not block traffic")
    with report.open("x", encoding="utf-8") as stream:
        json.dump({"status": "passed", "maintenance_http_503": True, "source_shutdown": True}, stream)


if __name__ == "__main__":
    main()
