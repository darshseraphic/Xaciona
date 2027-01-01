"""Exercise the Windows password handoff without a database or real credentials."""
import os
import subprocess
import sys
import time

import pytest

from deployment.windows_native_runtime import current_user_sid
from deployment.windows_process import owned_process

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows named pipes and job objects")


def make_pipe():
    import secrets
    from deployment.windows_initdb_pipe import PasswordPipe
    return PasswordPipe(r"\\.\pipe\xaciona-test-" + secrets.token_hex(24), current_user_sid())


def test_password_handoff_to_child():
    pipe = make_pipe()
    try:
        code = "import sys; f=open(sys.argv[1],'rb'); sys.exit(0 if f.readline()==b'synthetic-test-only\\n' else 1)"
        with owned_process([sys.executable, "-c", code, pipe.name],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=subprocess.CREATE_NO_WINDOW) as process:
            pipe.send("synthetic-test-only", process, time.monotonic() + 10)
            assert process.wait(timeout=10) == 0
    finally:
        pipe.close()


def test_missing_client_times_out_and_job_is_cleaned():
    pipe = make_pipe()
    started = time.monotonic()
    try:
        with owned_process([sys.executable, "-c", "import time; time.sleep(30)"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=subprocess.CREATE_NO_WINDOW) as process:
            with pytest.raises(TimeoutError, match="handoff timed out"):
                pipe.send("synthetic-test-only", process, time.monotonic() + .4)
        assert process.poll() is not None
        assert time.monotonic() - started < 10
    finally:
        pipe.close()


def test_early_child_exit_does_not_block_pipe_cleanup():
    pipe = make_pipe()
    try:
        with owned_process([sys.executable, "-c", "raise SystemExit(7)"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=subprocess.CREATE_NO_WINDOW) as process:
            assert process.wait(timeout=10) == 7
            with pytest.raises(OSError, match="exited before"):
                pipe.send("synthetic-test-only", process, time.monotonic() + 10)
    finally:
        pipe.close()
