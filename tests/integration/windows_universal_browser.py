"""Explicitly approved Windows browser acceptance against a private test cluster.

No browser settings or profile databases are edited. Opening normal windows may
add ordinary history entries. Only the exact temporary hosts entry and test CA
are removed, and no existing application process is stopped.
"""
import argparse
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import threading
import time

from deployment import windows_hosts as hosts
from deployment import windows_native as native
from deployment import windows_native_runtime as rt
from deployment import windows_web_tls as web


def browser_cases():
    program = [Path(p) for p in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"),
                                 os.environ.get("LOCALAPPDATA")) if p]
    local = Path(os.environ["LOCALAPPDATA"])
    definitions = (
        ("Edge", "Microsoft/Edge/Application/msedge.exe", local / "Microsoft/Edge/User Data", "--inprivate"),
        ("Chrome", "Google/Chrome/Application/chrome.exe", local / "Google/Chrome/User Data", "--incognito"),
        ("Firefox", "Mozilla Firefox/firefox.exe", None, "-private-window"),
    )
    for name, suffix, profiles, private in definitions:
        exe = next((root / suffix for root in program if (root / suffix).is_file()), None)
        if not exe:
            yield name + " unavailable", None
            continue
        yield name + " default", [str(exe)]
        if profiles and profiles.is_dir():
            second = next((p.name for p in sorted(profiles.iterdir())
                           if p.is_dir() and p.name.startswith("Profile ") and p.name[8:].isdigit()), None)
            if second:
                yield name + " second", [str(exe), "--profile-directory=" + second]
            else:
                yield name + " second unavailable", None
        yield name + " private", [str(exe), private]
    yield "Windows default browser", []


def page(username, password, result_path, cookie_prefix):
    # Credentials belong only to the newly created synthetic account.
    values = json.dumps({"username": username, "password": password, "result": result_path,
                         "csrf": cookie_prefix + "oc_csrf"})
    return """<!doctype html><meta charset=utf-8><title>XACIONA browser probe</title>
<p id=status>Running isolated XACIONA browser checks...</p><script>
const cfg = """ + values + """;
const checks = {};
const csrf = () => document.cookie.split('; ').find(x => x.startsWith(cfg.csrf + '='))?.split('=')[1];
async function call(path, method='GET', body, binary=false) {
  const headers = {};
  if (csrf()) headers['X-Xaciona-CSRF'] = csrf();
  if (body !== undefined && !binary) headers['Content-Type'] = 'application/json';
  const response = await fetch(path, {method, headers, credentials:'same-origin',
    body: body === undefined ? undefined : binary ? body : JSON.stringify(body)});
  if (!response.ok) throw Error('HTTP ' + response.status);
  return response;
}
(async () => {
  try {
    checks.secure = window.isSecureContext;
    await call('/api/login', 'POST', {username:cfg.username,password:cfg.password});
    checks.login = !!csrf();
    const data = await (await call('/api/groups')).json();
    const groups = Array.isArray(data) ? data : data.groups;
    const group = groups.find(g => g.name === 'General').id;
    const payload = new TextEncoder().encode('synthetic browser file');
    const upload = await (await call('/api/uploads','POST',{group_id:group,name:'browser.txt',size:payload.length})).json();
    await call('/api/uploads/' + upload.id + '?offset=0','PUT',payload,true);
    await call('/api/uploads/' + upload.id + '/complete','POST');
    const downloaded = await (await call('/api/files/' + upload.id)).text();
    checks.file = downloaded === 'synthetic browser file';
    checks.wss = await new Promise(resolve => {
      const ws = new WebSocket('wss://' + location.host + '/ws');
      const timer = setTimeout(() => { ws.close(); resolve(false); }, 10000);
      ws.onopen = () => ws.send(JSON.stringify({type:'ping'}));
      ws.onmessage = e => { if (JSON.parse(e.data).type === 'pong') {
        clearTimeout(timer); ws.close(); resolve(true); } };
      ws.onerror = () => { clearTimeout(timer); resolve(false); };
    });
  } catch (_) { checks.error = true; }
  await fetch(cfg.result, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(checks)});
  document.getElementById('status').textContent = 'XACIONA isolated browser checks finished.';
})();
</script>"""


def run(home, marker, paths, creds, password):
    if os.environ.get("XACIONA_UNIVERSAL_BROWSER_TEST") != "1" or os.name != "nt":
        raise RuntimeError("Explicit Windows browser-test approval is required.")
    cer, _, cert, key = web.ensure(home)
    added_hosts = False
    added_ca = False
    server = thread = None
    native.start_pg(paths, marker, creds)
    try:
        print("Checking temporary Windows hostname mapping.", flush=True)
        kind = hosts.plan("add")
        if kind == "conflict" or hosts.resolved_addresses() - {"127.0.0.1"}:
            raise RuntimeError("Conflicting hostname resolution; no hosts changes made.")
        if kind == "append":
            added_hosts = True
            hosts.elevate("add")
        if not hosts.is_local():
            raise RuntimeError("Windows does not resolve the test hostname exclusively to loopback.")
        print("Checking temporary CurrentUser CA trust.", flush=True)
        if not web.store_action(cer, "check"):
            added_ca = True
            web.store_action(cer, "add")
        print("Starting isolated HTTPS application for browser checks.", flush=True)
        from deployment.serve import validate
        with native.application_environment(paths, marker, creds):
            os.environ["XACIONA_ALLOWED_HOSTS"] = "xaciona.local,localhost,127.0.0.1"
            validate()
            from app.main import app
            import uvicorn
            tokens, results = {}, {}
            cookie_prefix = "xprobe_" + secrets.token_hex(8) + "_"
            cookie_names = ("oc_session", "oc_csrf", "oc_2fa_challenge")
            lock = threading.Lock()
            cases = list(browser_cases())
            for label, command in cases:
                if command is not None:
                    tokens[secrets.token_urlsafe(24)] = label
            async def wrapped(scope, receive, send):
                path = scope.get("path", "")
                parts = path.split("/")
                if (scope["type"] == "http" and len(parts) == 4 and parts[1] == "__xaciona_test"
                        and parts[2] in tokens and parts[3] in ("page", "result")):
                    from starlette.responses import HTMLResponse, Response
                    token = parts[2]
                    if parts[3] == "page" and scope["method"] == "GET":
                        response = HTMLResponse(page("ci_user", password, f"/__xaciona_test/{token}/result", cookie_prefix),
                                                headers={"Cache-Control": "no-store"})
                    elif parts[3] == "result" and scope["method"] == "POST":
                        body = b""
                        while True:
                            message = await receive()
                            body += message.get("body", b"")
                            if len(body) > 2048:
                                break
                            if not message.get("more_body"):
                                break
                        try:
                            result = json.loads(body)
                            with lock:
                                results[tokens[token]] = all(result.get(k) is True for k in ("secure", "login", "file", "wss"))
                        except (ValueError, AttributeError):
                            pass
                        response = Response(status_code=204)
                        for name in cookie_names:
                            response.delete_cookie(cookie_prefix + name, path="/", secure=True, samesite="strict")
                    else:
                        response = Response(status_code=405)
                    await response(scope, receive, send)
                else:
                    # Browser cookies are scoped by host, not port. Isolate this
                    # rehearsal from any real XACIONA session in the profile.
                    scope = dict(scope)
                    headers = []
                    for name, value in scope.get("headers", []):
                        if name.lower() == b"cookie":
                            selected = []
                            for item in value.decode("latin1").split(";"):
                                key_name, sep, val = item.strip().partition("=")
                                if sep and key_name.startswith(cookie_prefix) and key_name[len(cookie_prefix):] in cookie_names:
                                    selected.append(key_name[len(cookie_prefix):] + "=" + val)
                            if selected:
                                headers.append((name, "; ".join(selected).encode("latin1")))
                        else:
                            headers.append((name, value))
                    scope["headers"] = headers
                    async def isolated_send(message):
                        if message["type"] == "http.response.start":
                            message = dict(message)
                            rewritten = []
                            for name, value in message.get("headers", []):
                                if name.lower() == b"set-cookie":
                                    key_name, sep, rest = value.partition(b"=")
                                    if sep and key_name.decode("latin1") in cookie_names:
                                        value = cookie_prefix.encode() + key_name + sep + rest
                                    else:
                                        continue
                                rewritten.append((name, value))
                            message["headers"] = rewritten
                        await send(message)
                    await app(scope, receive, isolated_send)
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            listeners = native.loopback_sockets(port)
            server = uvicorn.Server(uvicorn.Config(wrapped, host="127.0.0.1", port=port,
                ssl_certfile=str(cert), ssl_keyfile=str(key), proxy_headers=False, access_log=False))
            thread = threading.Thread(target=server.run, kwargs={"sockets": listeners}, daemon=True)
            thread.start()
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.1)
            if not server.started:
                raise RuntimeError("Isolated application did not start.")
            web.verify_listener(port, web.PRIMARY, web.ensure(home)[1])
            for token, label in tokens.items():
                url = f"https://{web.PRIMARY}:{port}/__xaciona_test/{token}/page"
                command = next(c for n, c in cases if n == label)
                print("Testing", label, flush=True)
                if command:
                    subprocess.Popen([*command, url], close_fds=True)
                else:
                    os.startfile(url)
                deadline = time.monotonic() + 50
                while label not in results and time.monotonic() < deadline:
                    time.sleep(0.2)
                print(label, "PASS" if results.get(label) else "FAIL or timeout", flush=True)
            for label, command in cases:
                if command is None:
                    print(label, flush=True)
            server.should_exit = True
            thread.join(timeout=30)
            for listener in listeners:
                listener.close()
            if not all(results.get(label) for label in tokens.values()):
                raise RuntimeError("One or more browser checks failed or timed out.")
    finally:
        if server:
            server.should_exit = True
        if thread:
            thread.join(timeout=30)
        try:
            native.stop_pg(paths, marker, creds)
        finally:
            try:
                if added_ca and web.store_action(cer, "check"):
                    web.store_action(cer, "remove")
                    if web.store_action(cer, "check"):
                        raise RuntimeError("Synthetic CA removal was not confirmed.")
            finally:
                if added_hosts and hosts.plan("remove") == "erase":
                    hosts.elevate("remove")
                    if hosts.plan("remove") != "none":
                        raise RuntimeError("Managed test hosts entry removal was not confirmed.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approved-temporary-hosts-and-ca", action="store_true")
    args = parser.parse_args()
    if not args.approved_temporary_hosts_and_ca or os.environ.get("XACIONA_UNIVERSAL_BROWSER_TEST") != "1":
        raise SystemExit("Explicit temporary hosts and CA approval is required.")
    home = native.installation_path()
    marker, paths = native.read_marker(home), native.layout(home)
    creds = rt.credentials(paths["credentials"] / "database.dpapi")
    # The parent rehearsal supplies this synthetic account password through stdin.
    import sys
    password = sys.stdin.readline().rstrip("\r\n")
    if not password:
        raise SystemExit("Synthetic test account required.")
    run(home, marker, paths, creds, password)


if __name__ == "__main__":
    main()
