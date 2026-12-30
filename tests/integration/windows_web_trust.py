"""Explicitly authorized, temporary CurrentUser trust test for Windows.

The CA is synthetic and constrained to XACIONA local names. It is removed by
exact certificate identity in a finally block. No application data is used.
"""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import ssl
import tempfile
import threading

from deployment import windows_native_runtime as rt
from deployment import windows_web_tls as web
from tests.integration.windows_browser_probe import chromium_executable, verify


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-temporary-current-user-root", action="store_true")
    args = parser.parse_args()
    if os.name != "nt" or not args.confirm_temporary_current_user_root:
        raise SystemExit("Explicit approval of temporary CurrentUser root trust is required.")
    if not chromium_executable():
        raise SystemExit("Edge or Chrome is required for this test.")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}')

        def log_message(self, *_):
            pass

    with tempfile.TemporaryDirectory(prefix="xaciona-web-trust-") as temp:
        home = Path(temp) / "private"
        rt.create_private_home(home)
        cer, _, cert, key = web.ensure(home)
        print("Synthetic web CA SHA-256:", web.fingerprint(cer), flush=True)
        if web.store_action(cer, "check"):
            raise SystemExit("Unexpected pre-existing test CA trust; no changes made.")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                try:
                    web.store_action(cer, "add")
                    verify(web.FALLBACK, server.server_port, home)
                finally:
                    web.store_action(cer, "remove")
                    if web.store_action(cer, "check"):
                        raise RuntimeError("Test CA remains trusted. Remove the displayed fingerprint in CurrentUser Root.")
            finally:
                server.shutdown()
                thread.join(timeout=5)
    print("Browser HTTPS trust and hostname validation passed; synthetic CA removed.")


if __name__ == "__main__":
    main()
