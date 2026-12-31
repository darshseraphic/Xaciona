"""Headless CI-only browser check. No DNS overrides or TLS bypasses."""
from pathlib import Path
import re
import subprocess
import tempfile

from deployment import windows_native_runtime as rt
from tests.integration.windows_process import owned_process


def chromium_executable():
    import os
    roots = [os.environ.get(k) for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
    for suffix in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe"):
        for root in filter(None, roots):
            path = Path(root) / suffix
            if path.is_file():
                return path
    return None


def verify(host, port, home):
    browser = chromium_executable()
    if not browser:
        raise rt.NativeError("A Chromium browser is required for this CI probe.")
    with tempfile.TemporaryDirectory(prefix="browser-probe-", dir=home) as temp:
        args = [str(browser), f"--user-data-dir={Path(temp) / 'profile'}", "--headless=new",
                "--no-first-run", "--disable-gpu", "--dump-dom", f"https://{host}:{port}/healthz"]
        # Chromium descendants can inherit stdout/stderr. On Windows, killing
        # the parent of a captured pipe does not guarantee EOF for communicate.
        with tempfile.TemporaryFile() as output:
            with owned_process(args, stdin=subprocess.DEVNULL, stdout=output,
                               stderr=subprocess.DEVNULL) as process:
                try:
                    code = process.wait(timeout=60)
                except subprocess.TimeoutExpired:
                    raise rt.NativeError("Browser HTTPS verification timed out.") from None
            output.seek(0)
            body = output.read(1024 * 1024).decode("utf-8", errors="replace")
        if code or not re.search(r'"status"\s*:\s*"ok"', body):
            raise rt.NativeError("Browser HTTPS verification failed.")
