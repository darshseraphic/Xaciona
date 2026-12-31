"""Best-effort private LAN listener sharing the local application's event loop."""
import asyncio
from contextlib import contextmanager
import hashlib
import http.client
import json
import os
import ssl
import subprocess
import sys
import threading
import time

from deployment import windows_access_tls as tls, windows_lan as lan
from deployment import windows_native_runtime as rt, windows_web_tls as web


def preference(home, enabled=None):
    path = home / "lan-preference.json"
    rt.reject_links(path)
    if enabled is not None:
        rt.write_json(path, {"enabled": bool(enabled)})
    if not path.exists():
        return True
    try:
        value = json.loads(path.read_text(encoding="utf-8"))["enabled"]
        if not isinstance(value, bool):
            raise ValueError()
        return value
    except (OSError, ValueError, KeyError, TypeError):
        raise rt.NativeError("LAN preference is invalid. Local HTTPS remains available.") from None


def attempt_key(row):
    value = f"{row['index']}|{row['address']}|{row['subnet']}"
    return hashlib.sha256(value.encode()).hexdigest()


def attempted(home, row, record=False):
    path = home / "lan-auto-attempts.json"
    rt.reject_links(path)
    try:
        values = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        if not isinstance(values, list):
            raise ValueError()
    except (OSError, ValueError):
        raise rt.NativeError("LAN attempt state is invalid. Use --lan for an explicit retry.") from None
    key = attempt_key(row)
    if record and key not in values:
        rt.write_json(path, (values + [key])[-64:])
    return key in values


def verify_security(address, port, ca):
    """Exercise real TLS, unauthenticated HTTP and the WSS rejection boundary."""
    context = ssl.create_default_context(cafile=str(ca))
    conn = http.client.HTTPSConnection(address, port, context=context, timeout=5)
    try:
        conn.request("GET", "/api/me")
        response = conn.getresponse()
        response.read(4096)
        if response.status not in (401, 403):
            raise rt.NativeError("The application did not reject an unauthenticated request.")
    finally:
        conn.close()
    conn = http.client.HTTPSConnection(address, port, context=context, timeout=5)
    try:
        conn.request("GET", "/ws", headers={
            "Connection": "Upgrade", "Upgrade": "websocket", "Sec-WebSocket-Version": "13",
            "Sec-WebSocket-Key": __import__("base64").b64encode(os.urandom(16)).decode(),
            "Origin": f"https://{address}:{port}"})
        response = conn.getresponse()
        response.read(4096)
        if response.status != 403:
            raise rt.NativeError("The application did not reject an unauthenticated WebSocket.")
    finally:
        conn.close()


class Controller:
    def __init__(self, home, marker, port, mode="auto"):
        self.home, self.marker, self.port, self.mode = home, marker, port, mode
        self.done = threading.Event()
        self.lock = threading.Lock()
        self.loop = self.server = self.future = None
        self.active = False

    def start(self, loop):
        self.loop = loop
        threading.Thread(target=self._work, name="xaciona-lan", daemon=True).start()

    def _notice(self, reason):
        print(f"\nLAN access: {reason}\nLocal HTTPS remains available. "
              "Use start.bat --lan to retry or select an interface.", flush=True)

    def _choose(self):
        rows = lan.candidates()
        if self.mode == "explicit" and len(rows) > 1:
            if not sys.stdin.isatty():
                raise rt.NativeError("Interface selection requires an interactive terminal.")
            for i, row in enumerate(rows, 1):
                print(f"{i}. {row['name']} — {row['address']} ({row['subnet']})", flush=True)
            choice = input("Select a private interface number, or press Enter to cancel: ").strip()
            if not choice.isdigit() or not 1 <= int(choice) <= len(rows):
                raise rt.NativeError("Interface selection cancelled.")
            row = rows[int(choice) - 1]
            rt.write_json(self.home / "lan-interface.json", {"index": row["index"], "name": row["name"]})
            return row
        selected = self.home / "lan-interface.json"
        rt.reject_links(selected)
        if selected.exists():
            try:
                saved = json.loads(selected.read_text(encoding="utf-8"))
                matches = [r for r in rows if r["index"] == saved["index"] and r["name"] == saved["name"]]
                if len(matches) == 1:
                    return matches[0]
            except (OSError, ValueError, KeyError, TypeError):
                raise rt.NativeError("The saved LAN interface selection is invalid. Use --lan to select it again.") from None
        return lan.select(rows)

    def _work(self):
        sock = None
        try:
            if self.mode == "off":
                preference(self.home, enabled=False)
                lan.firewall("remove", self.home, self.marker)
                self._notice("Disabled by preference.")
                return
            if self.mode == "explicit":
                preference(self.home, enabled=True)
            if not preference(self.home):
                self._notice("Disabled by preference.")
                return
            row = self._choose()
            address, subnet = row["address"], row["subnet"]
            if self.done.is_set():
                return
            firewall_ready = lan.firewall("check", self.home, self.marker, address, subnet, self.port, True)
            if not firewall_ready and self.mode != "explicit" and attempted(self.home, row):
                raise rt.NativeError("Firewall approval was previously attempted. Use --lan to retry.")
            material = tls.ensure(self.home, "lan-access-v2", (web.PRIMARY, lan.hostname(self.marker)),
                                  ("127.0.0.1", address), ("127.0.0.1/32", *(str(n) for n in lan.PRIVATE)))
            if not firewall_ready:
                attempted(self.home, row, record=True)
                print("\nPrivate LAN access requires Windows Firewall approval. Local HTTPS is already running.", flush=True)
                lan.firewall("add", self.home, self.marker, address, subnet, self.port, True)
                if not lan.firewall("check", self.home, self.marker, address, subnet, self.port, True):
                    raise rt.NativeError("The scoped firewall rule could not be verified.")
            if self.done.is_set():
                return
            if self.done.is_set():
                return
            if row not in lan.candidates():
                raise rt.NativeError("The selected interface changed during setup. Retry with --lan.")
            # Bind only the selected interface after firewall and TLS preparation.
            from deployment.windows_native import lan_socket
            sock = lan_socket(address, self.port)
            with self.lock:
                if self.done.is_set():
                    return
                coro = self._serve(sock, row, material)
                try:
                    self.future = asyncio.run_coroutine_threadsafe(coro, self.loop)
                except RuntimeError:
                    coro.close()
                    raise
                sock = None
            deadline = time.monotonic() + 15
            while not self.done.wait(0.1) and time.monotonic() < deadline:
                if self.future.done():
                    self.future.result()
                    raise rt.NativeError("The LAN HTTPS listener stopped.")
                if self.server and self.server.started:
                    break
            else:
                raise rt.NativeError("LAN HTTPS startup timed out.")
            web.verify_health(self.port, address, material[1], address=address)
            verify_security(address, self.port, material[1])
            self.active = True
            print("\n==================================================\nPrivate LAN access enabled\n"
                  f"Other devices: https://{address}:{self.port}/\n"
                  f"Public CA: {material[0]}\nCA SHA-256: {web.fingerprint(material[0])}\n"
                  "Transfer only the public CA and verify its fingerprint on each device.\n"
                  "==================================================", flush=True)
            while not self.done.wait(15):
                rows = lan.candidates()
                if row not in rows:
                    raise rt.NativeError("The selected private interface changed. LAN listener stopped.")
                if self.future.done():
                    raise rt.NativeError("The LAN HTTPS listener stopped.")
        except (rt.NativeError, OSError, ValueError, http.client.HTTPException, RuntimeError, subprocess.SubprocessError) as exc:
            if not self.done.is_set():
                self._notice(str(exc) if isinstance(exc, rt.NativeError) else "LAN configuration or HTTPS verification failed.")
        finally:
            self.active = False
            if sock is not None:
                sock.close()
            self.request_stop()

    async def _serve(self, sock, row, material):
        import uvicorn
        from app.main import app
        from app.request_security import AllowedHostMiddleware, set_runtime_host
        from app.ws_security import WS_MAX_MESSAGE_BYTES
        address, subnet = row["address"], row["subnet"]
        class LanServer(uvicorn.Server):
            @contextmanager
            def capture_signals(self):
                yield
            def install_signal_handlers(self):
                pass
        try:
            if self.done.is_set():
                return
            set_runtime_host(address, True)
            target = AllowedHostMiddleware(lan.restrict_app(app, subnet),
                                           allowed_hosts=(address, web.PRIMARY, lan.hostname(self.marker)))
            self.server = LanServer(uvicorn.Config(target, host=address, port=self.port,
                ssl_certfile=str(material[2]), ssl_keyfile=str(material[3]), lifespan="off",
                ws="websockets", ws_max_size=WS_MAX_MESSAGE_BYTES,
                proxy_headers=False, log_level="warning", access_log=False, timeout_graceful_shutdown=10))
            await self.server.serve(sockets=[sock])
        finally:
            set_runtime_host(address, False)
            sock.close()

    def request_stop(self):
        self.done.set()
        if self.server:
            self.server.should_exit = True

    async def close(self):
        with self.lock:
            self.request_stop()
            future = self.future
        if future:
            try:
                await asyncio.wait_for(asyncio.wrap_future(future), timeout=15)
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                future.cancel()
