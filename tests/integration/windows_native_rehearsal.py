"""Explicit Windows-only native deployment rehearsal; uses a new temporary home."""
import http.cookiejar
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

from deployment import windows_native as native
from deployment import windows_native_runtime as rt
from deployment import windows_web_tls as web


def command(env, name, *, check=True):
    return subprocess.run([sys.executable, "-m", "deployment.windows_native", name],
                          env=env, check=check, stdout=subprocess.DEVNULL)


def available_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_health(process, base, context):
    import psutil
    from urllib.parse import urlsplit
    port = urlsplit(base).port
    for _ in range(120):
        if process.poll() is not None:
            raise RuntimeError("Native application exited before readiness")
        try:
            parent = psutil.Process(process.pid)
            candidates = [parent, *parent.children(recursive=True)]
            owns_listener = any(c.status == psutil.CONN_LISTEN and c.laddr.port == port
                                for p in candidates for c in p.net_connections(kind="tcp")
                                if c.laddr)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            owns_listener = False
        if not owns_listener:
            time.sleep(1)
            continue
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                                 urllib.request.HTTPSHandler(context=context))
            with opener.open(base + "/healthz", timeout=2) as response:
                if response.status == 200:
                    return
        except (OSError, urllib.error.URLError):
            time.sleep(1)
    raise RuntimeError("Native application readiness timed out")


def smoke(base, password, context):
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=context), urllib.request.HTTPCookieProcessor(jar))
    headers = {"Origin": base}

    def request(path, method="GET", body=None, binary=False):
        if body is not None and not binary:
            headers["Content-Type"] = "application/json"
            body = json.dumps(body).encode()
        else:
            headers.pop("Content-Type", None)
        req = urllib.request.Request(base + path, data=body, headers=headers, method=method)
        with opener.open(req, timeout=20) as response:
            data = response.read()
        return data if binary else json.loads(data or b"{}")

    request("/api/login", "POST", {"username": "ci_user", "password": password})
    assert all(c.secure for c in jar)
    headers["X-Xaciona-CSRF"] = next(c.value for c in jar if c.name == "oc_csrf")
    groups = request("/api/groups")
    if isinstance(groups, dict):
        groups = groups["groups"]
    gid = next(g["id"] for g in groups if g["name"] == "General")
    payload = b"native deployment integrity"
    upload = request("/api/uploads", "POST", {"group_id": gid, "name": "ci.txt", "size": len(payload)})["id"]
    request(f"/api/uploads/{upload}?offset=0", "PUT", payload, binary=True)
    request(f"/api/uploads/{upload}/complete", "POST")
    assert request(f"/api/files/{upload}", binary=True) == payload
    request(f"/api/groups/{gid}/polls", "POST", {"question": "CI", "options": ["A", "B", "C"]})
    from urllib.parse import urlsplit
    from websockets.sync.client import connect
    import inspect
    port = urlsplit(base).port
    cookies = "; ".join(f"{c.name}={c.value}" for c in jar)
    header_arg = "additional_headers" if "additional_headers" in inspect.signature(connect).parameters else "extra_headers"
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        with connect(f"wss://{web.PRIMARY}:{port}/ws", sock=sock, ssl=context,
                     server_hostname=web.PRIMARY, origin=base, **{header_arg: {"Cookie": cookies}}) as ws:
            ws.send('{"type":"ping"}')
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                # The hub may send a presence notification when the socket opens.
                if json.loads(ws.recv(timeout=max(0.1, deadline - time.monotonic())))["type"] == "pong":
                    break
            else:
                raise AssertionError("Authenticated WSS ping was not acknowledged.")


def main():
    if os.name != "nt" or os.environ.get("XACIONA_NATIVE_INTEGRATION") != "1":
        raise SystemExit("Explicit Windows disposable integration authorization required.")
    with tempfile.TemporaryDirectory(prefix="xaciona-native-ci-") as parent:
        home = Path(parent) / "private"
        env = dict(os.environ, XACIONA_NATIVE_HOME=str(home), XACIONA_WEB_PORT=str(available_port()),
                   XACIONA_NO_PAUSE="1")
        os.environ["XACIONA_NATIVE_HOME"] = str(home)
        command(env, "prepare")
        marker = native.read_marker(home)
        paths = native.layout(home)
        # A deployment rehearsal must not request host firewall changes.
        from deployment.windows_lan_auto import preference
        preference(home, enabled=False)
        creds = rt.credentials(paths["credentials"] / "database.dpapi")
        password = secrets.token_urlsafe(24)
        # Seed only this verified private target, using its migration role.
        native.start_pg(paths, marker, creds)
        try:
            with native.application_environment(paths, marker, creds, "migrator"):
                from app.database.config import load_database_settings
                from deployment.create_admin import create_first_admin
                from app.security import hash_password
                create_first_admin(load_database_settings(), "ci_admin", secrets.token_urlsafe(24))
                import psycopg
                opts = native.pg_opts(paths, marker, creds, "xaciona")
                opts.update(user="xaciona_migrator", password=creds["migrator"])
                with psycopg.connect(**opts) as conn:
                    conn.execute("SET LOCAL ROLE xaciona_owner")
                    uid = conn.execute("INSERT INTO xaciona.users(username,display_name,password_hash,is_admin,created_at) "
                        "VALUES (%s,%s,%s,0,%s) RETURNING id",
                        ("ci_user", "CI", hash_password(password), int(time.time()))).fetchone()[0]
                    gid = conn.execute("SELECT id FROM xaciona.groups WHERE name='General'").fetchone()[0]
                    conn.execute("INSERT INTO xaciona.members(group_id,user_id,role) VALUES (%s,%s,'admin')", (gid, uid))
                    conn.execute("INSERT INTO xaciona.user_settings(user_id) VALUES (%s)", (uid,))
        finally:
            native.stop_pg(paths, marker, creds)
        if os.environ.get("XACIONA_UNIVERSAL_BROWSER_TEST") == "1":
            subprocess.run([sys.executable, "-m", "tests.integration.windows_universal_browser",
                            "--approved-temporary-hosts-and-ca"], input=password + "\n", text=True,
                           env=env, check=True)
            return
        original_keys = {n: rt.digest(paths["application"] / n) for n in ("audit.key", "rate_limit.key", "totp.key")}
        cer, ca, _, _ = web.ensure(home)
        context = ssl.create_default_context(cafile=str(ca))
        base = "https://" + web.PRIMARY + ":" + env["XACIONA_WEB_PORT"]
        resolver = socket.getaddrinfo
        def test_resolver(host, *args, **kwargs):
            return resolver("127.0.0.1" if host == web.PRIMARY else host, *args, **kwargs)
        socket.getaddrinfo = test_resolver
        for cycle in range(2):
            launch = (["cmd.exe", "/d", "/c", "start.bat", "--no-browser"] if cycle == 0 else
                      [sys.executable, "-m", "deployment.windows_native", "start", "--no-browser"])
            process = subprocess.Popen(launch, cwd=native.REPO, env=env, stdout=subprocess.DEVNULL)
            try:
                wait_health(process, base, context)
                if os.environ.get("XACIONA_CI_WEB_TRUST") == "1":
                    if os.environ.get("GITHUB_ACTIONS") != "true":
                        raise RuntimeError("Trust-store testing is limited to an ephemeral GitHub runner.")
                    web.store_action(cer, "add")
                    try:
                        from tests.integration.windows_browser_probe import verify
                        verify(web.FALLBACK, int(env["XACIONA_WEB_PORT"]), home)
                    finally:
                        web.store_action(cer, "remove")
                smoke(base, password, context)
                assert command(env, "start", check=False).returncode != 0
                if cycle == 0:
                    # Simulate only a verified private-cluster interruption.
                    native.stop_pg(paths, marker, creds)
                    time.sleep(3)
                    wait_health(process, base, context)
                    smoke(base, password, context)
            finally:
                command(env, "stop", check=False)
                process.wait(timeout=75)
            assert process.returncode == 0
        assert original_keys == {n: rt.digest(paths["application"] / n) for n in original_keys}
        socket.getaddrinfo = resolver
        assert native.read_marker(home)["system_identifier"] == marker["system_identifier"]
        print("Native PostgreSQL install, TLS, roles, runtime, restart and recovery passed.")


if __name__ == "__main__":
    main()
