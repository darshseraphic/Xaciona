"""PE inspection and loader preflight without executing synthetic images."""
import io
import os
import struct
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from deployment import windows_native_runtime as rt
from deployment import windows_pe as pe


def image(dependencies=(), machine=0x8664):
    data = bytearray(2048)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3c, 0x80)
    data[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<HH", data, 0x84, machine, 1)
    struct.pack_into("<H", data, 0x94, 240)
    opt = 0x98
    struct.pack_into("<H", data, opt, 0x20b)
    struct.pack_into("<I", data, opt + 60, 0x200)
    struct.pack_into("<II", data, opt + 112 + 8, 0x1000, (len(dependencies) + 1) * 20)
    struct.pack_into("<IIII", data, opt + 240 + 8, 0x600, 0x1000, 0x600, 0x200)
    pos = 0x400
    for i, name in enumerate(dependencies):
        struct.pack_into("<IIIII", data, 0x200 + i * 20, 1, 0, 0, 0x1000 + pos - 0x200, 1)
        encoded = name.encode() + b"\0"
        data[pos:pos + len(encoded)] = encoded
        pos += len(encoded)
    return data


def test_recursive_imports_and_architecture(tmp_path):
    binary, system = tmp_path / "bin", tmp_path / "system"
    binary.mkdir()
    system.mkdir()
    for name in ("initdb.exe", "postgres.exe", "pg_ctl.exe", "pg_controldata.exe"):
        (binary / name).write_bytes(image(["libpq.dll"]))
    (binary / "libpq.dll").write_bytes(image(["gssapi64.dll", "kernel32.dll"]))
    (system / "kernel32.dll").touch()
    report = pe.dependency_report(binary, system)
    assert report["missing"] == ["gssapi64.dll"]
    (binary / "gssapi64.dll").write_bytes(image(machine=0x14c))
    assert pe.dependency_report(binary, system)["invalid"] == ["gssapi64.dll (not x64)"]
    (binary / "gssapi64.dll").write_bytes(image())
    assert pe.dependency_report(binary, system)["missing"] == []
    (binary / "initdb.exe").unlink()
    assert "initdb.exe" in pe.dependency_report(binary, system)["missing"]


def test_windows_directories_precede_private_library_directory(tmp_path):
    binary, library, system, windows = (tmp_path / "bin", tmp_path / "lib",
                                        tmp_path / "system", tmp_path / "windows")
    binary.mkdir()
    library.mkdir()
    system.mkdir()
    windows.mkdir()
    for name in ("initdb.exe", "postgres.exe", "pg_ctl.exe", "pg_controldata.exe"):
        (binary / name).write_bytes(image(["shared.dll"]))
    (binary / "libpq.dll").write_bytes(image())
    (library / "shared.dll").write_bytes(image(["private-dependency.dll"]))
    (system / "shared.dll").touch()

    (library / "windows-shadowed.dll").write_bytes(image())
    (windows / "windows-shadowed.dll").touch()
    (binary / "initdb.exe").write_bytes(image(["shared.dll", "windows-shadowed.dll"]))
    report = pe.dependency_report(binary, system, library, windows)

    # Standard Windows loader search checks System32 and the Windows directory before PATH.
    assert "shared.dll" not in report["imports"]
    assert report["missing"] == []


def test_recursive_imports_resolve_from_private_library_directory(tmp_path):
    binary, library, system = tmp_path / "bin", tmp_path / "lib", tmp_path / "system"
    binary.mkdir()
    library.mkdir()
    system.mkdir()
    for name in ("initdb.exe", "postgres.exe", "pg_ctl.exe", "pg_controldata.exe"):
        (binary / name).write_bytes(image(["libpq.dll"]))
    (binary / "libpq.dll").write_bytes(image(["runtime-only.dll"]))
    (library / "runtime-only.dll").write_bytes(image(["support.dll"]))
    (library / "support.dll").write_bytes(image(["kernel32.dll"]))
    (system / "kernel32.dll").touch()

    report = pe.dependency_report(binary, system, library)

    assert report["missing"] == []
    assert report["invalid"] == []
    assert "runtime-only.dll" in report["imports"]["libpq.dll"]
    assert "support.dll" in report["imports"]["runtime-only.dll"]


def test_delay_imports_are_resolved_and_reported(tmp_path):
    binary, system = tmp_path / "bin", tmp_path / "system"
    binary.mkdir()
    system.mkdir()
    for name in ("initdb.exe", "postgres.exe", "pg_ctl.exe", "pg_controldata.exe", "libpq.dll"):
        (binary / name).write_bytes(image())
    data = image()
    opt = 0x98
    struct.pack_into("<I", data, opt + 108, 16)
    struct.pack_into("<II", data, opt + 112 + 13 * 8, 0x1100, 64)
    struct.pack_into("<IIIIIIII", data, 0x300, 1, 0x1200, 0, 0, 0, 0, 0, 0)
    data[0x400:0x40d] = b"optional.dll\0"
    (binary / "initdb.exe").write_bytes(data)
    report = pe.dependency_report(binary, system)
    assert report["delay_imports"] == {"initdb.exe": ["optional.dll"]}
    assert report["missing"] == ["optional.dll"]
    (binary / "optional.dll").write_bytes(image())
    assert pe.dependency_report(binary, system)["missing"] == []


def test_invalid_delay_descriptor_fails_closed(tmp_path):
    data = image()
    struct.pack_into("<I", data, 0x98 + 108, 16)
    struct.pack_into("<II", data, 0x98 + 112 + 13 * 8, 0x1100, 32)
    struct.pack_into("<IIIIIIII", data, 0x300, 1, 0x1200, 0, 0, 0, 0, 0, 0)
    data[0x400:0x40d] = b"optional.dll\0"
    path = tmp_path / "bad.exe"
    path.write_bytes(data)
    with pytest.raises(ValueError, match="Unterminated PE delay"):
        pe.image_imports(path)


@pytest.mark.parametrize("missing", ["gssapi64.dll", "vcruntime140.dll"])
def test_preflight_stops_before_launch_on_missing_dependency(tmp_path, monkeypatch, missing):
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    monkeypatch.setattr(pe, "dependency_report", lambda *args: {
        "imports": {}, "missing": [missing], "invalid": []})
    monkeypatch.setattr(rt, "pg_command", lambda *args, **kw: pytest.fail("must not launch"))
    with pytest.raises(rt.NativeError, match=missing):
        rt.verify_runtime(tmp_path)


def test_preflight_checks_all_versions_and_loader_status(tmp_path, monkeypatch):
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    monkeypatch.setattr(pe, "dependency_report", lambda *args: {
        "imports": {}, "missing": [], "invalid": []})
    calls = []
    def probe(runtime, name, *args, **kwargs):
        calls.append(name)
        return SimpleNamespace(returncode=0, stdout=name + " (PostgreSQL) 18.7")
    monkeypatch.setattr(rt, "pg_command", probe)
    assert len(rt.verify_runtime(tmp_path)["probes"]) == 4
    assert calls == ["postgres", "initdb", "pg_ctl", "pg_controldata"]
    monkeypatch.setattr(rt, "pg_command", lambda *a, **kw: SimpleNamespace(
        returncode=3221225781, stdout=""))
    with pytest.raises(rt.NativeError, match="0xC0000135"):
        rt.verify_runtime(tmp_path)


def test_preflight_passes_all_private_and_system_search_directories(tmp_path, monkeypatch):
    from unittest.mock import Mock

    root = tmp_path / "Windows"
    runtime = tmp_path / "runtime"
    monkeypatch.setenv("SystemRoot", str(root))
    report = Mock(return_value={"imports": {}, "missing": [], "invalid": []})
    monkeypatch.setattr(pe, "dependency_report", report)
    monkeypatch.setattr(rt, "pg_command", lambda runtime, name, *a, **kw:
                        SimpleNamespace(returncode=0, stdout=name + " (PostgreSQL) 18.7"))
    rt.verify_runtime(runtime)
    report.assert_called_once_with(runtime / "bin", root / "System32", runtime / "lib", root)


def test_child_environment_does_not_use_global_postgres_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("SystemRoot", str(tmp_path / "windows"))
    monkeypatch.setenv("PATH", "unrelated-postgres")
    monkeypatch.setenv("PGPASSWORD", "synthetic")
    runtime = tmp_path / "runtime"
    env = rt.pg_environment(runtime)
    assert "PGPASSWORD" not in env
    assert "unrelated-postgres" not in env["PATH"]
    path_entries = env["PATH"].split(os.pathsep)
    assert path_entries == [str(runtime / "bin"), str(tmp_path / "windows" / "System32"),
                            str(tmp_path / "windows"), str(runtime / "lib")]
    assert os.pathsep in env["PATH"]
    assert os.environ["PATH"] == "unrelated-postgres"


def test_failure_diagnostics_do_not_echo_child_secrets():
    stdout = io.BytesIO(b"synthetic-password could not open private-file")
    stderr = io.BytesIO(b"password=synthetic-password arbitrary secret")
    error = rt.initdb_failure(3221225781, stdout, stderr, "synthetic-password", rt.time.monotonic())
    assert "0xC0000135" in str(error)
    assert "synthetic-password" not in str(error)
    assert "private-file" not in str(error)


def test_runtime_integrity_failure_precedes_executable_checks(tmp_path, monkeypatch):
    from deployment import windows_native
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "unexpected.dll").write_bytes(b"changed")
    (tmp_path / "runtime-files.json").write_text('{"bin/initdb.exe": "expected"}')
    monkeypatch.setattr(rt, "verify_runtime", lambda *a: pytest.fail("unverified runtime launched"))
    with pytest.raises(rt.NativeError, match="integrity verification"):
        windows_native.runtime_install(tmp_path, {"runtime": runtime})


@pytest.mark.parametrize("early", [True, False])
def test_initdb_failure_is_reported_safely(tmp_path, monkeypatch, early):
    import subprocess
    from deployment import windows_initdb_pipe, windows_process
    class Pipe:
        def __init__(self, *args):
            pass
        def send(self, *args):
            if early:
                raise OSError("handoff failed")
        def close(self):
            pass
    @contextmanager
    def process(args, **kwargs):
        kwargs["stderr"].write(b"could not open synthetic-password")
        yield SimpleNamespace(pid=123, poll=lambda: 3221225781, wait=lambda **kw: 3221225781)
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    monkeypatch.setattr(rt, "current_user_sid", lambda: "synthetic-sid")
    monkeypatch.setattr(windows_initdb_pipe, "PasswordPipe", Pipe)
    monkeypatch.setattr(windows_process, "owned_process", process)
    with pytest.raises(rt.NativeError, match="0xC0000135") as error:
        rt.initdb_with_password(tmp_path, tmp_path / "cluster", "synthetic-password")
    assert "synthetic-password" not in str(error.value)
    assert "could not open" in str(error.value)
