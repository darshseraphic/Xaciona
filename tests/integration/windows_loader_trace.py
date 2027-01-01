"""CI-only Process Monitor capture around the Windows native PostgreSQL rehearsal.

The raw PML/CSV recordings remain inside the runner's temporary directory.
Only a sanitized DLL lookup summary is written to the workflow artifact.
"""
from collections import Counter, defaultdict
import csv
import hashlib
import io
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
MAX_ARCHIVE = 64 * 1024 * 1024
MAX_TRACE = 256 * 1024 * 1024
MAX_CSV = 256 * 1024 * 1024


class TraceError(RuntimeError):
    """A fixed, non-sensitive loader-trace diagnostic."""


def install_tool(directory):
    """Download the pinned Sysinternals archive and verify Microsoft's signature."""
    archive = directory / "ProcessMonitor.zip"
    deadline = time.monotonic() + 90
    total = 0
    with urllib.request.urlopen(URL, timeout=60) as response, archive.open("xb") as output:
        while block := response.read(1024 * 1024):
            total += len(block)
            if total > MAX_ARCHIVE or time.monotonic() > deadline:
                raise TraceError("Process Monitor archive exceeded its download budget")
            output.write(block)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
        raise TraceError("Process Monitor archive checksum mismatch")

    tool = directory / "Procmon64.exe"
    with zipfile.ZipFile(archive) as package:
        tool.write_bytes(package.read("Procmon64.exe"))

    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = (
        "$s=Get-AuthenticodeSignature -LiteralPath $env:XACIONA_TRACE_TOOL; "
        "if ($s.Status -ne 'Valid' -or "
        "$s.SignerCertificate.GetNameInfo('SimpleName',$false) -ne 'Microsoft Corporation') { exit 1 }"
    )
    env = {key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"}
    env.update(XACIONA_TRACE_TOOL=str(tool), PSModulePath=str(powershell.parent / "Modules"))
    try:
        subprocess.run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
            env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        raise TraceError("Process Monitor Authenticode verification failed") from None
    return tool


def start_capture(tool, recording):
    """Start the documented Procmon64 backing-file capture mode."""
    args = [str(tool), "/AcceptEula", "/Quiet", "/Minimized", "/BackingFile", str(recording)]
    try:
        process = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        raise TraceError("Process Monitor capture could not be started") from None

    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if recording.exists() and recording.stat().st_size > 0:
            return process
        code = process.poll()
        if code is not None:
            raise TraceError(f"Process Monitor capture process exited with code {code}")
        time.sleep(0.2)
    raise TraceError("Process Monitor did not create its backing file")


def stop_capture(tool, process):
    """Stop the capture using the documented /Terminate switch."""
    try:
        result = subprocess.run(
            [str(tool), "/Terminate", "/Quiet"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        raise TraceError("Process Monitor termination command could not complete") from None
    if result.returncode:
        raise TraceError(f"Process Monitor termination returned code {result.returncode}")
    if process is not None:
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            # /Terminate is authoritative; a wrapper process may outlive the capture.
            process.poll()


def export_csv(tool, recording, csv_path):
    """Export the PML with Procmon's documented /OpenLog and /SaveAs switches."""
    if not recording.is_file():
        raise TraceError("Process Monitor backing file was not created")
    if recording.stat().st_size > MAX_TRACE:
        raise TraceError("Process Monitor backing file exceeded the size limit")
    try:
        result = subprocess.run(
            [str(tool), "/OpenLog", str(recording), "/SaveAs", str(csv_path), "/Quiet", "/AcceptEula"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=90,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        raise TraceError("Process Monitor CSV export could not complete") from None
    if result.returncode:
        raise TraceError(f"Process Monitor CSV export returned code {result.returncode}")
    if not csv_path.is_file():
        raise TraceError("Process Monitor CSV export produced no file")
    if csv_path.stat().st_size > MAX_CSV:
        raise TraceError("Process Monitor CSV exceeded the size limit")


def decode_csv_bytes(data):
    """Decode Procmon's Unicode CSV export, accepting UTF-16 or UTF-8 BOMs."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    return data.decode("utf-8-sig")


def csv_event_records(text):
    """Yield only the fields needed for DLL resolution analysis."""
    reader = csv.DictReader(io.StringIO(text, newline=""))
    if not reader.fieldnames:
        raise TraceError("Process Monitor CSV has no header row")
    names = {name.strip().casefold(): name for name in reader.fieldnames if name}
    required = {"process name", "pid", "operation", "path", "result"}
    if not required.issubset(names):
        raise TraceError("Process Monitor CSV is missing required columns")

    for row in reader:
        yield {
            "process": row.get(names["process name"], ""),
            "pid": row.get(names["pid"], ""),
            "operation": row.get(names["operation"], ""),
            "path": row.get(names["path"], ""),
            "result": row.get(names["result"], ""),
        }


def summarize_event(event):
    """Reduce one raw event to an allowlisted tuple; never retain full paths/details."""
    path_text = str(event.get("path", ""))
    if not path_text:
        return None
    path = PureWindowsPath(path_text)
    name = path.name.lower()
    process = str(event.get("process", "")).lower()
    result = str(event.get("result", "")).upper()
    operation = str(event.get("operation", ""))
    allowed_results = {
        "NAME NOT FOUND", "PATH NOT FOUND", "SUCCESS", "ACCESS DENIED",
        "INVALID IMAGE FORMAT", "BAD IMAGE",
    }
    allowed_operations = {"CreateFile", "Load Image", "QueryOpen", "CreateFileMapping"}
    if (
        process not in {"initdb.exe", "postgres.exe", "pg_ctl.exe"}
        or not name.endswith(".dll")
        or not all(char in "abcdefghijklmnopqrstuvwxyz0123456789._-" for char in name)
        or result not in allowed_results
        or operation not in allowed_operations
    ):
        return None

    parts = [part.lower() for part in path.parts]
    private_runtime = any("xaciona-native-ci-" in part for part in parts)
    location = (
        "private-bin" if "bin" in parts and private_runtime
        else "private-lib" if "lib" in parts and private_runtime
        else "system32" if "system32" in parts
        else "windows" if "windows" in parts
        else "other"
    )
    pid_text = str(event.get("pid", ""))
    pid = int(pid_text) if pid_text.isdecimal() and len(pid_text) <= 10 else None
    return process, name, location, result, operation, pid


def summarize_csv(csv_path):
    """Return sanitized events and likely unresolved DLL candidates."""
    raw = csv_path.read_bytes()
    text = decode_csv_bytes(raw)
    counts = Counter()
    groups = defaultdict(lambda: {"failed": 0, "locations": set(), "loaded": False})

    for event in csv_event_records(text):
        item = summarize_event(event)
        if item is None:
            continue
        process, dll, location, result, operation, pid = item
        counts[item] += 1
        group = groups[(process, pid, dll)]
        if operation == "Load Image" and result == "SUCCESS":
            group["loaded"] = True
        if result in {"NAME NOT FOUND", "PATH NOT FOUND", "ACCESS DENIED", "INVALID IMAGE FORMAT", "BAD IMAGE"}:
            group["failed"] += 1
            group["locations"].add(location)

    events = [
        {"process": process, "dll": dll, "location": location, "result": result,
         "operation": operation, "pid": pid, "count": count}
        for (process, dll, location, result, operation, pid), count in
        sorted(counts.items(), key=lambda item: str(item[0]))
    ]
    unresolved = [
        {"process": process, "pid": pid, "dll": dll, "failed_lookups": group["failed"],
         "locations": sorted(group["locations"])}
        for (process, pid, dll), group in sorted(groups.items())
        if group["failed"] and not group["loaded"]
    ]
    return events, unresolved


def write_report(destination, report):
    destination.mkdir(parents=True, exist_ok=True)
    temporary = destination / "loader-trace.json.tmp"
    target = destination / "loader-trace.json"
    temporary.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    temporary.replace(target)


def main():
    if (
        os.name != "nt"
        or os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("XACIONA_NATIVE_LOADER_TRACE") != "1"
        or os.environ.get("XACIONA_NATIVE_INTEGRATION") != "1"
    ):
        raise SystemExit("Explicit Windows GitHub Actions diagnostic authorization required.")

    destination = Path(os.environ["XACIONA_NATIVE_DIAGNOSTICS"])
    report = {
        "trace": "unavailable",
        "method": "procmon64-documented-command-line",
        "events": [],
        "suspected_unresolved_dlls": [],
    }
    with tempfile.TemporaryDirectory(
        prefix="xaciona-loader-", dir=os.environ["RUNNER_TEMP"], ignore_cleanup_errors=True
    ) as temporary:
        directory = Path(temporary)
        recording = directory / "loader.pml"
        csv_path = directory / "loader.csv"
        tool = None
        capture_process = None
        phase = "install"
        try:
            tool = install_tool(directory)
            phase = "start-capture"
            capture_process = start_capture(tool, recording)
            report["trace"] = "started"
        except (OSError, ValueError, KeyError, TraceError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
            report["trace"] = "unavailable"
            report["diagnostic_error_stage"] = phase
            report["diagnostic_error_type"] = type(exc).__name__
            report["diagnostic_error"] = str(exc)[:240] if isinstance(exc, TraceError) else "tool setup failed"
            print("::warning::Scoped Process Monitor capture unavailable; native rehearsal will still run.", flush=True)

        result = None
        try:
            result = subprocess.run(
                [sys.executable, "-u", "-m", "tests.integration.windows_native_rehearsal"],
                check=False,
            )
        finally:
            if tool is not None and report["trace"] == "started":
                try:
                    phase = "stop-capture"
                    stop_capture(tool, capture_process)
                    phase = "export-csv"
                    export_csv(tool, recording, csv_path)
                    phase = "parse-csv"
                    report["events"], report["suspected_unresolved_dlls"] = summarize_csv(csv_path)
                    report["trace"] = "summarized" if report["events"] else "no-matching-events"
                except (OSError, ValueError, UnicodeError, TraceError, csv.Error, subprocess.SubprocessError) as exc:
                    report["trace"] = "finalization-failed"
                    report["diagnostic_error_stage"] = phase
                    report["diagnostic_error_type"] = type(exc).__name__
                    report["diagnostic_error"] = str(exc)[:240] if isinstance(exc, TraceError) else "trace processing failed"
            try:
                write_report(destination, report)
            except OSError:
                print("::warning::Could not write the sanitized loader trace report.", flush=True)

    return result.returncode if result is not None else 1


if __name__ == "__main__":
    raise SystemExit(main())
