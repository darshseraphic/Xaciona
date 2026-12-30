"""Probe the browser's standard .localhost resolution on a synthetic responder.

This does not change DNS, trust stores, or the installed application. HTTPS
trust is exercised separately by windows_native_rehearsal on ephemeral CI.
"""
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import subprocess
import tempfile
import threading

from deployment import windows_web_tls as web
from tests.integration.windows_browser_probe import chromium_executable


def main():
    if os.name != "nt" or os.environ.get("XACIONA_WEB_RESOLUTION_TEST") != "1":
        raise SystemExit("Explicit Windows browser probe authorization required.")
    browser = chromium_executable()
    if not browser:
        raise SystemExit("Edge or Chrome is required for this CI probe.")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"XACIONA-LOOPBACK-PROBE")

        def log_message(self, *_):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory(prefix="xaciona-browser-probe-") as temp:
                args = [str(browser), f"--user-data-dir={Path(temp) / 'profile'}", "--headless=new",
                        "--no-first-run", "--disable-gpu", "--dump-dom", f"http://{web.FALLBACK}:{server.server_port}/"]
                result = subprocess.run(args, capture_output=True, text=True, timeout=60)
                if result.returncode or "XACIONA-LOOPBACK-PROBE" not in result.stdout:
                    raise SystemExit("Browser .localhost resolution failed.")
        finally:
            server.shutdown()
            thread.join(timeout=5)
    print("Browser .localhost loopback resolution passed.")


if __name__ == "__main__":
    main()
