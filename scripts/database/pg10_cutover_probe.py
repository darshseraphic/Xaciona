"""Start the migrated synthetic application and exercise it on the disposable target."""
import json
import os
from pathlib import Path
import sys


def main():
    import psycopg
    from tools.database_migration.pg10_rehearsal import validate_target
    db = os.environ["XACIONA_DB_NAME"]
    port = int(os.environ["XACIONA_DB_PORT"])
    validate_target("127.0.0.1", port, db)
    if os.environ.get("XACIONA_PG10_SYNTHETIC_REHEARSAL") != "1":
        raise RuntimeError("Synthetic rehearsal required")
    with psycopg.connect(host="127.0.0.1", port=port, dbname=db, user="xaciona_migrator",
            password=os.environ["XACIONA_PG10_VERIFY_PASSWORD"], sslmode="verify-full", gssencmode="disable",
            sslrootcert=os.environ["XACIONA_DB_SSL_ROOT_CERT"]) as conn:
        identity = conn.execute("SELECT current_database(),system_identifier::text,"
            "(SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()) FROM pg_control_system()").fetchone()
        if identity != (db, os.environ["XACIONA_PG10_SYSTEM_ID"], True):
            raise RuntimeError("Disposable cluster identity mismatch")
    from fastapi.testclient import TestClient
    from app.main import app
    origin = {"Origin": "http://testserver"}
    password = os.environ["XACIONA_PG10_SYNTHETIC_PASSWORD"]
    with TestClient(app) as client:
        if client.get("/healthz").status_code != 200:
            raise RuntimeError("Migrated application health failed")
        sessions = []
        for username in ("synthetic_manager", "synthetic_outsider"):
            client.cookies.clear()
            response = client.post("/api/login", json={"username": username, "password": password}, headers=origin)
            response.raise_for_status()
            if not client.cookies.get("oc_session"):
                raise RuntimeError("Synthetic authentication failed")
            sessions.append(dict(client.cookies))
        def headers(cookies):
            return {**origin, "Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items()),
                    "X-Xaciona-CSRF": cookies["oc_csrf"]}
        response = client.post("/api/dm", json={"user_id": 3}, headers=headers(sessions[0]))
        response.raise_for_status()
        group = response.json()["id"]
        with client.websocket_connect("/ws", headers=headers(sessions[1])) as receiver:
            with client.websocket_connect("/ws", headers=headers(sessions[0])) as sender:
                sender.send_json({"type": "send", "group_id": group, "body": "Synthetic cutover probe"})
                for _ in range(20):
                    event = receiver.receive_json()
                    if event.get("type") == "message" and event.get("message", {}).get("body") == "Synthetic cutover probe":
                        break
                else:
                    raise RuntimeError("Synthetic message delivery failed")
        client.get(f"/api/groups/{group}/messages", headers=headers(sessions[1])).raise_for_status()
        for cookies in sessions:
            client.post("/api/logout", headers=headers(cookies)).raise_for_status()
    with Path(sys.argv[1]).open("x", encoding="utf-8") as stream:
        json.dump({"status": "passed", "health": True, "authentication": True, "messaging": True,
                   "shutdown": True, "production_cutover_authorized": False}, stream)


if __name__ == "__main__":
    main()
