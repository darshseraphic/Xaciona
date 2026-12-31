import json
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

import pytest

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows launcher integration")


@pytest.fixture
def installation(tmp_path):
    scripts = tmp_path / "scripts/deploy"
    scripts.mkdir(parents=True)
    for name in ("setup.ps1", "Xaciona.ComposeInstall.psm1"):
        shutil.copy2(ROOT / "scripts/deploy" / name, scripts / name)
    shutil.copy2(ROOT / "start.bat", tmp_path / "start.bat")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    shutil.copy2(ROOT / "tests/fixtures/fake_compose_docker.py", bin_dir / "fake_docker.py")
    (bin_dir / "docker.cmd").write_text(
        '@echo off\n"%FAKE_DOCKER_PYTHON%" -B "%~dp0fake_docker.py" %*\nexit /b %errorlevel%\n',
        encoding="ascii",
    )
    env = os.environ.copy()
    for name in ("XACIONACHAT_DATA", "XACIONA_DATA", "OFFICECHAT_DATA", "XACIONA_PROJECT_NAME",
                 "COMPOSE_PROJECT_NAME", "COMPOSE_FILE"):
        env.pop(name, None)
    env.update(PATH=str(bin_dir) + os.pathsep + env["PATH"], XACIONA_NO_PAUSE="1",
               FAKE_ROOT=str(tmp_path), FAKE_DOCKER_PYTHON=sys.executable)
    return tmp_path, env


def launch(root, env, *args):
    if args == ("--check",):
        command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                   "-File", str(root / "scripts/deploy/setup.ps1"), "-Check"]
    else:
        command = ["cmd.exe", "/d", "/c", "start.bat", *(args or ("--compose",))]
    return subprocess.run(command, cwd=root, env=env,
                          capture_output=True, text=True, timeout=90)


def lock_file(path):
    # Deny all sharing so a setup attempt to open the SQLite file would fail.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.CreateFileW(str(path), 0x80000000, 0, None, 3, 0x80, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return lambda: kernel.CloseHandle(handle)


def test_marker_replacement_retries_a_transient_windows_file_lock(tmp_path):
    marker = tmp_path / "compose-install.json"
    marker.write_text("old", encoding="utf-8")
    signal = tmp_path / "started"
    release = lock_file(marker)

    def unlock():
        deadline = time.monotonic() + 15
        while not signal.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.15)
        release()

    thread = threading.Thread(target=unlock)
    thread.start()
    env = dict(os.environ, TEST_MARKER=str(marker), TEST_SIGNAL=str(signal),
               TEST_MODULE=str(ROOT / "scripts/deploy/Xaciona.ComposeInstall.psm1"))
    script = ("$ErrorActionPreference='Stop'; Import-Module $env:TEST_MODULE; "
              "[IO.File]::WriteAllText($env:TEST_SIGNAL,'1'); "
              "Write-XacionaInstallMarker $env:TEST_MARKER 'test-root' 'test-project' 'ready' @{}")
    try:
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive",
                                 "-ExecutionPolicy", "Bypass", "-Command", script],
                                env=env, capture_output=True, text=True, timeout=20)
    finally:
        thread.join(timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(marker.read_text(encoding="utf-8"))["phase"] == "ready"


def test_sqlite_preserved_and_postgres_resumes(installation):
    root, env = installation
    legacy = root / "data"
    legacy.mkdir()
    source = legacy / "officechat.db"
    source.write_bytes(b"synthetic SQLite sentinel")
    key = legacy / "audit.key"
    key.write_bytes(b"synthetic key sentinel")
    assert launch(root, env, "--check").returncode == 0
    marker = root / "deployment-state/compose-install.json"
    assert not marker.exists()
    release = lock_file(source)
    try:
        first = launch(root, env)
    finally:
        release()
    assert first.returncode == 0, first.stdout + first.stderr
    before = json.loads(marker.read_text(encoding="utf-8"))
    assert before["phase"] == "ready" and len(before["volumes"]) == 7
    second = launch(root, env)
    assert second.returncode == 0, second.stdout + second.stderr
    assert json.loads(marker.read_text(encoding="utf-8")) == before
    assert source.read_bytes() == b"synthetic SQLite sentinel"
    assert key.read_bytes() == b"synthetic key sentinel"
    calls = [json.loads(line) for line in (root / "docker-calls.jsonl").read_text().splitlines()]
    assert sum("up" in call for call in calls) == 2
    assert all("-p" in call for call in calls if "up" in call)


@pytest.mark.parametrize("damage", ["missing", "changed", "foreign-root"])
def test_incomplete_or_conflicting_installation_is_not_started(installation, damage):
    root, env = installation
    result = launch(root, env)
    assert result.returncode == 0, result.stdout + result.stderr
    marker = root / "deployment-state/compose-install.json"
    data = json.loads(marker.read_text(encoding="utf-8"))
    if damage == "foreign-root":
        data["root"] = str(root / "other")
        marker.write_text(json.dumps(data), encoding="utf-8")
    else:
        state_file = root / "docker-state.json"
        state = json.loads(state_file.read_text())
        name = data["project"] + "_postgres-data"
        if damage == "missing":
            del state["volumes"][name]
        else:
            state["volumes"][name]["created"] = "replacement"
        state_file.write_text(json.dumps(state))
    calls_file = root / "docker-calls.jsonl"
    before = sum('"up"' in line for line in calls_file.read_text().splitlines())
    assert launch(root, env).returncode != 0
    assert sum('"up"' in line for line in calls_file.read_text().splitlines()) == before


def test_unsafe_mount_and_unavailable_postgres_do_not_fall_back(installation):
    root, env = installation
    bad = launch(root, dict(env, FAKE_BAD_MOUNT="1"))
    assert bad.returncode != 0
    assert not (root / "deployment-state").exists()
    failed = launch(root, dict(env, FAKE_UP_FAIL="1"))
    assert failed.returncode != 0
    marker = json.loads((root / "deployment-state/compose-install.json").read_text(encoding="utf-8"))
    assert marker["phase"] == "initializing"
    resumed = launch(root, env)
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr


def test_sqlite_option_is_explicit(installation):
    root, env = installation
    bootstrap = root / "scripts/bootstrap/windows/bootstrap-xaciona.ps1"
    bootstrap.parent.mkdir(parents=True)
    bootstrap.write_text("Write-Host ('Selected backend: ' + $env:XACIONA_DB_BACKEND)\nexit 1\n")
    result = launch(root, env, "--sqlite-only")
    assert result.returncode != 0  # Stub stops before launching any application.
    assert "Selected backend: sqlite" in result.stdout
    assert not (root / "docker-calls.jsonl").exists()


def test_unmarked_project_requires_matching_container_directory(installation):
    root, env = installation
    first = launch(root, env)
    assert first.returncode == 0, first.stdout + first.stderr
    marker = root / "deployment-state/compose-install.json"
    project = json.loads(marker.read_text(encoding="utf-8"))["project"]
    marker.unlink()  # Simulate an installation from the earlier Compose launcher.
    explicit = dict(env, XACIONA_PROJECT_NAME=project)
    state_file = root / "docker-state.json"
    state = json.loads(state_file.read_text())
    container = next(iter(state["containers"].values()))
    container["root"] = str(root / "another-installation")
    state_file.write_text(json.dumps(state))
    assert launch(root, explicit).returncode != 0
    assert not marker.exists()
    container["root"] = str(root)
    state_file.write_text(json.dumps(state))
    adopted = launch(root, explicit)
    assert adopted.returncode == 0, adopted.stdout + adopted.stderr
    assert json.loads(marker.read_text(encoding="utf-8"))["project"] == project


def test_foreign_volume_labels_fail_closed(installation):
    root, env = installation
    (root / "docker-state.json").write_text(json.dumps({
        "volumes": {"chosen_postgres-data": {"project": "other", "key": "postgres-data", "created": "old"}},
        "containers": {},
    }))
    result = launch(root, dict(env, XACIONA_PROJECT_NAME="chosen"))
    assert result.returncode != 0
    assert not (root / "deployment-state").exists()
    calls = (root / "docker-calls.jsonl").read_text()
    assert '"up"' not in calls
