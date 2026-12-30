"""CI-only smoke test, piped into disposable Compose containers."""
import http.cookiejar
import json
import os
from pathlib import Path
import secrets
import sys
import time
import urllib.request

if os.environ.get("XACIONA_CI_SMOKE") != "1":
    raise SystemExit("CI smoke authorization required")

password_file = Path("/app/data/.ci-smoke-password")
if sys.argv[1] == "seed":
    import psycopg
    from app.security import hash_password
    password = secrets.token_urlsafe(32)
    with psycopg.connect(host="db", dbname="xaciona", user="xaciona_migrator",
            password=Path("/run/migrator/password").read_text(), sslmode="verify-full",
            sslrootcert="/run/ca/ca.crt", gssencmode="disable") as conn:
        conn.execute("SET LOCAL ROLE xaciona_owner")
        uid = conn.execute("INSERT INTO xaciona.users(username,display_name,password_hash,is_admin,created_at) "
                           "VALUES (%s,%s,%s,0,%s) RETURNING id",
                           ("ci_user", "CI", hash_password(password), int(time.time()))).fetchone()[0]
        gid = conn.execute("INSERT INTO xaciona.groups(name,kind,created_by,created_at) "
                           "VALUES ('General','chat',%s,%s) RETURNING id", (uid, int(time.time()))).fetchone()[0]
        conn.execute("INSERT INTO xaciona.members(group_id,user_id,role) VALUES (%s,%s,'admin')", (gid, uid))
        conn.execute("INSERT INTO xaciona.user_settings(user_id) VALUES (%s)", (uid,))
    with password_file.open("x", encoding="utf-8") as f:
        os.chmod(password_file, 0o600)
        f.write(password)
else:
    base = "http://127.0.0.1:8000"
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    headers = {"Origin": base}

    def request(path, method="GET", body=None, binary=False):
        if body is not None and not binary:
            headers["Content-Type"] = "application/json"
            body = json.dumps(body).encode()
        else:
            headers.pop("Content-Type", None)
        req = urllib.request.Request(base + path, data=body, headers=headers, method=method)
        with opener.open(req, timeout=20) as response:
            content = response.read()
        return content if binary else json.loads(content or b"{}")

    try:
        request("/api/login", "POST", {"username": "ci_user", "password": password_file.read_text()})
        # Cookie jar is retained explicitly by the processor.
        jar = next(h.cookiejar for h in opener.handlers if isinstance(h, urllib.request.HTTPCookieProcessor))
        headers["X-Xaciona-CSRF"] = next(c.value for c in jar if c.name == "oc_csrf")
        groups = request("/api/groups")
        if isinstance(groups, dict):
            groups = groups["groups"]
        gid = next(g["id"] for g in groups if g["name"] == "General")
        payload = b"CI file integrity"
        upload = request("/api/uploads", "POST", {"group_id": gid, "name": "ci.txt", "size": len(payload)})["id"]
        request(f"/api/uploads/{upload}?offset=0", "PUT", payload, binary=True)
        request(f"/api/uploads/{upload}/complete", "POST")
        assert request(f"/api/files/{upload}", binary=True) == payload
        request(f"/api/groups/{gid}/polls", "POST", {"question": "CI", "options": ["A", "B", "C"]})
        print("Compose authentication, file and poll smoke passed.")
    finally:
        password_file.unlink(missing_ok=True)
