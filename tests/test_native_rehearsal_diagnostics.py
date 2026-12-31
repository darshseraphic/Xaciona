"""Regression checks for bounded Windows native rehearsal execution."""
import os
import io
from contextlib import contextmanager
import subprocess
import sys
import time

import pytest

from deployment.native_stages import stage
from deployment import windows_native as native
from deployment import windows_native_runtime as rt
from tests.integration import windows_native_rehearsal as rehearsal


def test_stage_reports_success_and_failure_without_exception_contents(capsys):
    with stage("Example", enabled=True):
        pass
    with pytest.raises(ValueError):
        with stage("Failure", enabled=True):
            raise ValueError("private diagnostic")
    output = capsys.readouterr().out
    assert "START Example" in output and "OK Example" in output
    assert "FAIL Failure" in output and "elapsed=" in output
    assert "private diagnostic" not in output


def test_command_timeout_is_reported(monkeypatch):
    class Process:
        def wait(self, timeout):
            assert timeout == 45
            raise subprocess.TimeoutExpired("native", timeout)
    @contextmanager
    def owned(args, **kwargs):
        assert "--no-browser" in args
        yield Process()
    monkeypatch.setattr(rehearsal, "owned_process", owned)
    with pytest.raises(RuntimeError, match="start exceeded its 45s budget"):
        rehearsal.command({}, "start", check=False)


def test_provisioning_timeout_fails_closed(monkeypatch):
    def timeout(*args, **kwargs):
        assert kwargs["timeout"] == 300
        assert "stdout" in kwargs and "stderr" in kwargs
        raise subprocess.TimeoutExpired(args[0], 300)
    monkeypatch.delenv("XACIONA_NATIVE_STAGE_TRACE", raising=False)
    monkeypatch.setattr(native.subprocess, "run", timeout)
    with pytest.raises(rt.NativeError, match="provisioning timed out"):
        native.run_worker("_provision")


def test_download_deadline_removes_partial_archive(tmp_path, monkeypatch):
    ticks = iter((0, 601))
    monkeypatch.setattr(rt.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(rt.urllib.request, "urlopen", lambda *a, **kw: io.BytesIO(b"partial"))
    with pytest.raises(rt.NativeError, match="10-minute budget"):
        rt.download(tmp_path / "postgresql.zip")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="Windows job object integration")
def test_owned_job_releases_descendants_with_inherited_handles(tmp_path):
    from tests.integration.windows_process import owned_process
    import psutil
    pidfile = tmp_path / "child.pid"
    code = ("import subprocess,sys,time; from pathlib import Path; "
            "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)']); "
            "Path(sys.argv[1]).write_text(str(p.pid)); time.sleep(30)")
    with (tmp_path / "output").open("wb") as output:
        with owned_process([sys.executable, "-c", code, str(pidfile)],
                           stdout=output, stderr=subprocess.DEVNULL) as process:
            deadline = time.monotonic() + 10
            while not pidfile.exists() and time.monotonic() < deadline:
                time.sleep(.05)
            assert pidfile.exists()
            child = psutil.Process(int(pidfile.read_text()))
            assert child.is_running() and process.poll() is None
    try:
        child.wait(timeout=5)
    except psutil.NoSuchProcess:
        pass
    assert not child.is_running()
