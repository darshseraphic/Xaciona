"""Start XACIONA.   python run.py            (plain HTTP on port 8000)
                       python run.py --https    (self-signed certificate, port 8484)
"""
import argparse
import os
import getpass
import re
import time
import socket
import subprocess
import sys
import threading

def ensure_qrcode_dependency() -> None:
    """Install the QR-code runtime dependency if this existing venv predates it."""
    try:
        import qrcode  # noqa: F401
        from qrcode.image.svg import SvgPathImage  # noqa: F401
        return
    except ImportError:
        pass

    print("XACIONA needs the 'qrcode' Python package for authenticator setup.", flush=True)
    print("Installing the missing component into this Python environment...", flush=True)
    try:
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "qrcode>=7.4"],
            check=True,
        )
        # Verify the exact imports used by app.main before starting Uvicorn.
        import qrcode  # noqa: F401
        from qrcode.image.svg import SvgPathImage  # noqa: F401
    except (subprocess.CalledProcessError, ImportError) as exc:
        raise SystemExit(
            "XACIONA could not install its missing 'qrcode' component. "
            "Connect to the internet and run:\n"
            f'  "{sys.executable}" -m pip install -r requirements.txt\n'
            "Then start XACIONA again."
        ) from exc


# The requirements file already declares qrcode. This also repairs old virtual
# environments when run.py is launched directly instead of through start.bat.
ensure_qrcode_dependency()

import uvicorn

try:
    from app.config import DATA_DIR, MIN_PASSWORD_CHARS
except Exception as exc:
    # Importing app.config resolves the database settings. The database package
    # itself may raise before its error class can be imported, so identify only
    # that expected configuration exception and re-raise every other failure.
    if type(exc).__name__ == "DatabaseConfigurationError":
        raise SystemExit(f"XACIONA database configuration error: {exc}") from exc
    raise

from app.database.errors import DatabaseError
from app.db import db, initialize_database
from app.security import hash_password
from make_cert import lan_ip, make_cert


def announce_mdns(port: int, scheme: str):
    """Lets people type xaciona.local instead of an IP address. Optional: skipped if zeroconf is missing."""
    try:
        from zeroconf import ServiceInfo, Zeroconf
    except ImportError:
        return None
    try:
        info = ServiceInfo("_http._tcp.local.", "XACIONA._http._tcp.local.", port=port,
                           addresses=[socket.inet_aton(lan_ip())], server="xaciona.local.",
                           properties={"path": "/", "scheme": scheme})
        zc = Zeroconf()
        zc.register_service(info)
        return zc
    except Exception as exc:        # noqa: BLE001 - discovery is a nicety, never a reason to fail
        print(f"  (Name discovery unavailable: {exc})")
        return None


def start_mdns(port: int, scheme: str) -> dict:
    """Announce in the background: on some networks this takes a long time and must never delay startup."""
    holder: dict = {}

    def work() -> None:
        zc = announce_mdns(port, scheme)
        if zc:
            holder["zc"] = zc
            print(f"  Also reachable by name: {scheme}://xaciona.local:{port}", flush=True)

    threading.Thread(target=work, daemon=True).start()
    return holder


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0", help="0.0.0.0 = whole LAN, 127.0.0.1 = this computer only")
    ap.add_argument("--port", type=int)
    ap.add_argument("--https", action="store_true", help="serve over HTTPS (creates a self-signed certificate if needed)")
    ap.add_argument("--cert", help="certificate file (e.g. from mkcert)")
    ap.add_argument("--key", help="private key file for --cert")
    ap.add_argument("--no-mdns", action="store_true", help="don't announce xaciona.local")
    args = ap.parse_args()

    # First-run server setup: initialize and verify the configured backend before
    # reading or writing any account data.
    try:
        initialize_database()
    except DatabaseError as exc:
        raise SystemExit(f"XACIONA database startup failed: {exc}") from exc

    # The account entered in this terminal is the server administrator.
    with db() as conn:
        user_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    if user_count == 0:
        print("\nFirst-time XACIONA server setup — create the administrator account.", flush=True)
        username = input("Username: ").strip()
        password = getpass.getpass("Password: ")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username):
            raise SystemExit("Username must be 3-32 characters: letters, numbers, dot, dash or underscore.")
        if len(password) < MIN_PASSWORD_CHARS:
            raise SystemExit(f"Password must be at least {MIN_PASSWORD_CHARS} characters.")
        with db() as conn:
            cur = conn.execute(
                "INSERT INTO users (username, display_name, password_hash, is_admin, created_at) VALUES (?,?,?,?,?)",
                (username, username, hash_password(password), 1, int(time.time())))
            uid = cur.lastrowid
            gid = conn.execute("INSERT INTO groups (name, kind, created_by, created_at) VALUES ('General','chat',?,?)",
                               (uid, int(time.time()))).lastrowid
            conn.execute("INSERT INTO members VALUES (?,?,?)", (gid, uid, "admin"))
            conn.execute(
                "UPDATE security_state SET value='1',updated_at=? WHERE key='bootstrap_completed'",
                (int(time.time()),),
            )
        print("Administrator account created. You can now sign in to XACIONA.\n", flush=True)

    # Validate the persistent rate-limit key before starting Uvicorn. This makes
    # a missing, damaged, or database-mismatched key an actionable console error
    # instead of a browser connection timeout with an easily missed traceback.
    try:
        from app.rate_limit import initialize_key as initialize_rate_limit_key
        initialize_rate_limit_key()
        print("  Security storage: persistent rate-limit key verified.", flush=True)
    except Exception as exc:
        raise SystemExit(
            "XACIONA could not initialize its security storage. "
            "Check data/rate_limit.key and restore it together with data/officechat.db "
            "from the same backup if either was replaced.\n"
            f"Details: {exc}"
        ) from exc

    cert, key = args.cert, args.key
    if args.https and not cert:
        cert, key = str(DATA_DIR / "cert.pem"), str(DATA_DIR / "key.pem")
        from pathlib import Path
        if not Path(cert).exists():
            make_cert(Path(cert), Path(key))
            print("Created a self-signed certificate in", DATA_DIR, flush=True)
    if bool(cert) != bool(key):
        sys.exit("Give both --cert and --key.")
    https = bool(cert)
    scheme = "https" if https else "http"
    port = args.port or (8484 if https else 8000)

    # Make the launcher's advertised LAN address an approved Host before
    # Uvicorn imports app.main and constructs the ASGI middleware stack.
    configured_hosts = os.environ.get("XACIONA_ALLOWED_HOSTS", "localhost,127.0.0.1,::1,xaciona.local")
    host_items = [item.strip() for item in configured_hosts.split(",") if item.strip()]
    if args.host != "127.0.0.1":
        try:
            detected_lan_ip = lan_ip()
            if detected_lan_ip and detected_lan_ip not in host_items:
                host_items.append(detected_lan_ip)
        except Exception:
            pass
    os.environ["XACIONA_ALLOWED_HOSTS"] = ",".join(host_items)

    print("\nXACIONA is starting.", flush=True)
    print(f"  On this computer:  {scheme}://localhost:{port}")
    if args.host != "127.0.0.1":
        print(f"  On the network:    {scheme}://{lan_ip()}:{port}")
        print(f"  Local hostname:    {scheme}://xaciona.local:{port} (include the port)")
    print(f"  Readiness check:   {scheme}://localhost:{port}/healthz")
    if https and not args.cert:
        print("  Your browser will warn about the certificate the first time. That's expected: choose Advanced, then continue.")
    if not https:
        print("  Note: without --https, passwords cross the network unencrypted. Fine for a trial, not for confidential use.")
    print(f"  Data folder:       {DATA_DIR}")
    print("\n  XACIONA is running. Leave this window open. Close it or press Ctrl+C to stop.\n", flush=True)
    mdns = {} if args.no_mdns or args.host == "127.0.0.1" else start_mdns(port, scheme)
    try:
        trusted_proxy_peers = os.environ.get("XACIONA_TRUSTED_PROXY_CIDRS", "").strip() or "127.0.0.1,::1"
        uvicorn.run("app.main:app", host=args.host, port=port, ssl_certfile=cert, ssl_keyfile=key,
                    proxy_headers=True, forwarded_allow_ips=trusted_proxy_peers, log_level="info")
    finally:
        if mdns.get("zc"):
            mdns["zc"].close()


if __name__ == "__main__":
    main()
