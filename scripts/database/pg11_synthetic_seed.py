"""Create a file and encrypted TOTP state through the disposable application."""
import os
import time


def main():
    import httpx
    from scripts.database.pg95_load import application
    from app import main as core

    db = os.environ.get("XACIONA_DB_NAME", "")
    if not db.startswith("xaciona_pg95_load_") or not db.endswith("_test") or os.environ.get("XACIONA_DB_USER") != "xaciona_app":
        raise RuntimeError("Private synthetic target required")
    password = os.environ["XACIONA_PG95_PASSWORD"]
    with application(dict(os.environ), db) as (_, port, _):
        origin = f"http://127.0.0.1:{port}"
        with httpx.Client(base_url=origin, trust_env=False, headers={"Origin": origin}, timeout=20) as client:
            def login(name):
                client.cookies.clear()
                client.headers.pop("X-Xaciona-CSRF", None)
                response = client.post("/api/login", json={"username": name, "password": password})
                response.raise_for_status()
                client.headers["X-Xaciona-CSRF"] = client.cookies["oc_csrf"]
            login("pg95_user_0")
            groups = client.get("/api/groups").json()
            if isinstance(groups, dict):
                groups = groups["groups"]
            group = next(g["id"] for g in groups if g["name"] == "PG95 workload")
            payload = b"synthetic PG11 recovery payload"
            response = client.post("/api/uploads", json={"group_id": group, "name": "recovery.txt", "size": len(payload)})
            response.raise_for_status()
            upload = response.json()["id"]
            client.put(f"/api/uploads/{upload}?offset=0", content=payload).raise_for_status()
            client.post(f"/api/uploads/{upload}/complete").raise_for_status()
            login("pg95_user_2")
            response = client.post("/api/me/totp/setup", json={"password": password})
            response.raise_for_status()
            code = core._totp_code(response.json()["secret"], int(time.time()) // 30)
            client.post("/api/me/totp/enable", json={"code": code}).raise_for_status()


if __name__ == "__main__":
    main()
