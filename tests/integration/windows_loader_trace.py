"""CI-only, bounded Process Monitor capture around the native rehearsal.

Raw recordings stay in the runner's temporary directory. Only an allowlisted
summary is written to the native diagnostics artifact.
"""
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

URL = "https://download.sysinternals.com/files/ProcessMonitor.zip"
SHA256 = "f4156a80f127f65d40decdcedc7c50720f7bdbc9f81dce34e3a2f8d9737b561f"


def invoke(tool, *args, timeout=30):
    result = subprocess.run([str(tool), *map(str, args)], capture_output=True,
                            text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if result.returncode:
        raise RuntimeError("Process Monitor command failed")
    data = json.loads(result.stdout)
    if not isinstance(data, dict) or not data.get("ok"):
        raise RuntimeError("Process Monitor returned an unsuccessful response")
    return data


def install_tool(directory):
    archive = directory / "ProcessMonitor.zip"
    deadline = time.monotonic() + 90
    with urllib.request.urlopen(URL, timeout=60) as response, archive.open("xb") as output:
        total = 0
        while block := response.read(1024 * 1024):
            total += len(block)
            if total > 64 * 1024 * 1024 or time.monotonic() > deadline:
                raise RuntimeError("Process Monitor archive exceeds size limit")
            output.write(block)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
        raise RuntimeError("Process Monitor archive checksum mismatch")
    tool = directory / "procmonc64.exe"
    with zipfile.ZipFile(archive) as package:
        tool.write_bytes(package.read("procmonc64.exe"))
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = ("$s=Get-AuthenticodeSignature -LiteralPath $env:XACIONA_TRACE_TOOL; "
              "if ($s.Status -ne 'Valid' -or "
              "$s.SignerCertificate.GetNameInfo('SimpleName',$false) -ne 'Microsoft Corporation') { exit 1 }")
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    env.update(XACIONA_TRACE_TOOL=str(tool), PSModulePath=str(powershell.parent / "Modules"))
    subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
                   env=env, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    return tool


def event_records(value):
    """Find event objects without retaining command lines or arbitrary details."""
    if isinstance(value, dict):
        if all(isinstance(value.get(k), str) for k in ("path", "operation", "result")):
            yield value
        else:
            for item in value.values():
                yield from event_records(item)
    elif isinstance(value, list):
        for item in value:
            yield from event_records(item)


def summarize_event(event):
    path = PureWindowsPath(event["path"])
    name = path.name.lower()
    process = str(event.get("process", "")).lower()
    result = str(event["result"]).upper()
    operation = str(event["operation"])
    if (process not in {"initdb.exe", "postgres.exe", "pg_ctl.exe"} or
            not name.endswith(".dll") or not all(c in "abcdefghijklmnopqrstuvwxyz0123456789._-" for c in name) or
            result not in {"NAME NOT FOUND", "PATH NOT FOUND", "SUCCESS"} or
            operation not in {"CreateFile", "Load Image", "QueryOpen", "CreateFileMapping"}):
        return None
    parts = [p.lower() for p in path.parts]
    private_runtime = any("xaciona-native-ci-" in p for p in parts)
    location = ("private-bin" if "bin" in parts and private_runtime else
                "private-lib" if "lib" in parts and private_runtime else
                "system32" if "system32" in parts else "other")
    pid = str(event.get("pid", ""))
    return (process, name, location, result, operation, int(pid) if pid.isdecimal() and len(pid) <= 10 else None)


def collect(tool, recording):
    counts = {}
    cursor = None
    deadline = time.monotonic() + 60
    for _ in range(100):
        if time.monotonic() > deadline:
            raise RuntimeError("Process Monitor query budget exceeded")
        args = ["events", "query", "--input", recording, "--limit", "1000",
                "--fields", "process,pid,operation,path,result", "--include", "path", "ends-with", ".dll"]
        if cursor:
            args += ["--cursor", cursor]
        page = invoke(tool, *args)
        for event in event_records(page.get("data")):
            key = summarize_event(event)
            if key:
                counts[key] = counts.get(key, 0) + 1
        meta = page.get("meta", {})
        if not meta.get("has_more"):
            break
        cursor = meta.get("next_cursor")
        if not cursor:
            break
    return [{"process": p, "dll": d, "location": l, "result": r, "operation": o, "pid": pid, "count": n}
            for (p, d, l, r, o, pid), n in sorted(counts.items(), key=lambda item: str(item[0]))]


def main():
    if (os.name != "nt" or os.environ.get("GITHUB_ACTIONS") != "true" or
            os.environ.get("XACIONA_NATIVE_LOADER_TRACE") != "1" or
            os.environ.get("XACIONA_NATIVE_INTEGRATION") != "1"):
        raise SystemExit("Explicit Windows GitHub Actions diagnostic authorization required.")
    destination = Path(os.environ["XACIONA_NATIVE_DIAGNOSTICS"])
    destination.mkdir(parents=True, exist_ok=True)
    report = {"trace": "unavailable", "events": []}
    with tempfile.TemporaryDirectory(prefix="xaciona-loader-", dir=os.environ["RUNNER_TEMP"],
                                     ignore_cleanup_errors=True) as temporary:
        directory = Path(temporary)
        recording = directory / "loader.pml"
        tool = session = None
        try:
            tool = install_tool(directory)
            started = invoke(tool, "session", "start", "--output", recording, "--duration", "1800",
                             "--categories", "process,file-system", "--include", "image-path", "contains",
                             "xaciona-native-ci-", "--drop-filtered", "--yes", "--accept-eula")
            session = started.get("meta", {}).get("session_id")
            if not session:
                raise RuntimeError("Process Monitor returned no session ID")
            report["trace"] = "started"
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
            report["trace"] = "unavailable"
            report["diagnostic_error_type"] = type(exc).__name__
            print("::warning::Scoped loader tracing unavailable; native rehearsal still runs.", flush=True)
        try:
            result = subprocess.run([sys.executable, "-u", "-m", "tests.integration.windows_native_rehearsal"])
        finally:
            if session:
                try:
                    invoke(tool, "session", "stop", "--session", session)
                    report["events"] = collect(tool, recording)
                    report["trace"] = "summarized" if report["events"] else "no-matching-events"
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                    report["trace"] = "finalization-failed"
                    report["diagnostic_error_type"] = type(exc).__name__
                finally:
                    try:
                        invoke(tool, "session", "cleanup", "--session", session, "--yes")
                    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                        report["session_metadata_cleanup"] = "failed"
            try:
                (destination / "loader-trace.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
            except OSError:
                print("::warning::Could not write the sanitized loader trace report.", flush=True)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
