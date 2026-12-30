"""Child-only recovery verification using the existing PG-7 security verifier."""
import json
import os
from pathlib import Path


def main():
    from app.database.config import load_database_settings
    from tools.database_migration.pg7_integrity import verify_restored_database
    from scripts.database.pg9_recovery_verify import _file_reference_check

    settings = load_database_settings()
    database = settings.postgres_database
    if not database.startswith("xaciona_pg11_restore_") or not database.endswith("_test"):
        raise RuntimeError("Invalid disposable recovery target")
    data = Path(settings.data_dir)
    if os.environ.get("XACIONA_PG11_RUNTIME") == "1":
        report = {"status": "runtime_verified", "runtime": runtime_probe()}
    else:
        security = verify_restored_database(target_database=database, staging_data_dir=data)
        files = _file_reference_check(settings, database, data)
        missing = files["missing_payload_count"]
        manifest = json.loads((Path(__file__).resolve().parent / "pg6_waived_file_payloads.json").read_text(encoding="utf-8"))
        waived = set(manifest["file_id_sha256"])
        if manifest.get("phase") != "PG-6.3" or len(waived) != 5:
            raise RuntimeError("Invalid historical payload exclusion manifest")
        valid = (not files["size_mismatch_count"] and not files["orphaned_payload_count"]
                 and set(files["missing_payload_id_sha256"]) <= waived)
        if not valid or security["status"] != "passed":
            raise RuntimeError("Recovery integrity verification failed")
        report = {"status": "integrity_verified", "audit_verified": True, "key_markers_verified": True,
                  "totp_ciphertexts_decrypted": security["totp_ciphertexts_decrypted"],
                  "file_references": files["database_file_reference_count"],
                  "documented_missing_payloads": missing}
    Path(os.environ["XACIONA_PG11_REPORT"]).write_text(json.dumps(report), encoding="utf-8")


def runtime_probe():
    from fastapi.testclient import TestClient
    from app.main import app
    first, second = os.environ["XACIONA_PG11_PROBE_FIRST"], os.environ["XACIONA_PG11_PROBE_SECOND"]
    password = os.environ["XACIONA_PG11_PROBE_PASSWORD"]
    origin = {"Origin": "http://testserver"}
    with TestClient(app) as client:
        sessions = []
        for username in (first, second):
            client.cookies.clear()
            response = client.post("/api/login", json={"username": username, "password": password}, headers=origin)
            if response.status_code != 200 or not client.cookies.get("oc_session"):
                raise RuntimeError("Synthetic login failed")
            sessions.append(dict(client.cookies))
        def headers(cookies):
            return {**origin, "Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items()),
                    "X-Xaciona-CSRF": cookies["oc_csrf"]}
        groups = client.get("/api/groups", headers=headers(sessions[0])).json()
        if isinstance(groups, dict):
            groups = groups["groups"]
        gid = next(g["id"] for g in groups if g["name"] == os.environ["XACIONA_PG11_PROBE_GROUP"])
        with client.websocket_connect("/ws", headers=headers(sessions[1])) as receiver:
            with client.websocket_connect("/ws", headers=headers(sessions[0])) as sender:
                sender.send_json({"type": "send", "group_id": gid, "body": "PG11 recovery probe"})
                delivered = False
                for _ in range(20):
                    event = receiver.receive_json()
                    if event.get("type") == "message" and event.get("message", {}).get("body") == "PG11 recovery probe":
                        delivered = True
                        break
                if not delivered:
                    raise RuntimeError("Synthetic message delivery failed")
        if client.get(f"/api/groups/{gid}/messages", headers=headers(sessions[1])).status_code != 200:
            raise RuntimeError("Recovered message history failed")
        for cookies in sessions:
            if client.post("/api/logout", headers=headers(cookies)).status_code != 200:
                raise RuntimeError("Synthetic logout failed")
    return {"login": True, "messaging": True, "logout": True}


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        import traceback
        frames = [f"{Path(f.filename).name}:{f.lineno}" for f in traceback.extract_tb(exc.__traceback__)][-6:]
        Path(os.environ["XACIONA_PG11_REPORT"]).write_text(json.dumps(
            {"status": "failed", "error_type": type(exc).__name__, "frames": frames}), encoding="utf-8")
        raise SystemExit(1) from None
