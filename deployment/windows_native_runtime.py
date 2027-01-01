"""Private Windows PostgreSQL runtime primitives. No system service operations."""
import ctypes
from ctypes import wintypes
import csv
import hashlib
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import secrets
import re
import shutil
import stat
import subprocess
import tempfile
import time
import urllib.request
import zipfile

URL = "https://get.enterprisedb.com/postgresql/postgresql-18.7-4-windows-x64-binaries.zip"
SHA256 = "c9bf7cec5fc3943bd89a3212db22d23394b1b14fa021432395bd1cbd05e77347"
VERSION = "18.7"
MAX_ARCHIVE = 700 * 1024 * 1024
MAX_EXPANDED = 1200 * 1024 * 1024


class NativeError(RuntimeError):
    """A diagnostic safe to show without exposing credentials."""


def pg_environment(runtime):
    """Restrict DLL search via PATH to this runtime and Windows system directories."""
    root = Path(os.environ["SystemRoot"])
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith("PG") and k.upper() != "PATH"}
    env.update(PATH=os.pathsep.join(map(str, (Path(runtime).absolute() / "bin",
                                             root / "System32", root,
                                             Path(runtime).absolute() / "lib"))),
               LC_ALL="C", LANG="C", LANGUAGE="C")
    return env


def exit_status(code):
    return f"{code} (0x{code & 0xffffffff:08X})"


def diagnostic_report(name, report):
    destination = os.environ.get("XACIONA_NATIVE_DIAGNOSTICS")
    if destination:
        directory = Path(destination)
        directory.mkdir(parents=True, exist_ok=True)
        write_json(directory / name, report)


def verify_runtime(runtime):
    """Check imports and execute each required version probe before initdb is used."""
    from deployment.windows_pe import dependency_report, file_version
    runtime = Path(runtime).absolute()
    root = Path(os.environ["SystemRoot"])
    system = root / "System32"
    report = dependency_report(runtime / "bin", system, runtime / "lib", root)
    report["vc_runtime"] = {}
    if os.name == "nt":
        for name in ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll"):
            path = next((p for p in (runtime / "bin" / name, system / name) if p.is_file()), None)
            report["vc_runtime"][name] = file_version(path) if path else None
    report["probes"] = {}
    if not report["missing"] and not report["invalid"]:
        for name in ("postgres", "initdb", "pg_ctl", "pg_controldata"):
            try:
                result = pg_command(runtime, name, "--version", timeout=15)
                report["probes"][name] = {"exit": result.returncode}
                if result.returncode or not result.stdout.strip().endswith(" " + VERSION):
                    report["probes"][name]["version_ok"] = False
                    break
                report["probes"][name]["version_ok"] = True
            except NativeError:
                report["probes"][name] = {"error": "launch or timeout"}
                break
    # Only module names and numeric status codes are written to the optional CI artifact.
    diagnostic_report("runtime-dependencies.json", report)
    if report["missing"] or report["invalid"]:
        details = ", ".join(report["missing"] + report["invalid"])
        raise NativeError(f"Private PostgreSQL dependency preflight failed: {details}. "
                          "Check the official runtime and Microsoft Visual C++ 2015–2022 x64 prerequisites.")
    for name, probe in report["probes"].items():
        if not probe.get("version_ok"):
            code = exit_status(probe["exit"]) if "exit" in probe else "launch or timeout"
            raise NativeError(f"Private {name}.exe version preflight failed: {code}. "
                              "Check the private runtime and Microsoft Visual C++ x64 runtime.")
    return report


def digest(path):
    checksum = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def reject_links(path):
    """Reject symlinks and Windows junctions, including ancestor components."""
    path = Path(path).absolute()
    for part in (*reversed(path.parents), path):
        if part.exists() or part.is_symlink():
            info = part.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise NativeError("Installation paths must not contain reparse points.")


def write_new(path, data):
    path = Path(path)
    reject_links(path)
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def write_json(path, value):
    """Atomically replace only our own metadata file."""
    path = Path(path)
    reject_links(path)
    temp = path.with_name(path.name + "." + secrets.token_hex(8) + ".tmp")
    write_new(temp, json.dumps(value, sort_keys=True, indent=2).encode())
    os.replace(temp, path)


def download(destination):
    destination = Path(destination)
    if destination.exists():
        if digest(destination) != SHA256:
            raise NativeError("Cached PostgreSQL archive checksum mismatch.")
        return
    part = destination.with_name(destination.name + "." + secrets.token_hex(8) + ".part")
    try:
        deadline = time.monotonic() + 600
        next_report = 32 * 1024 * 1024
        with urllib.request.urlopen(URL, timeout=30) as response, part.open("xb") as output:
            total = 0
            while chunk := response.read(1024 * 1024):
                if time.monotonic() >= deadline:
                    raise NativeError("PostgreSQL download exceeded its 10-minute budget.")
                total += len(chunk)
                if total > MAX_ARCHIVE:
                    raise NativeError("PostgreSQL archive exceeds the size limit.")
                output.write(chunk)
                if os.environ.get("XACIONA_NATIVE_STAGE_TRACE") == "1" and total >= next_report:
                    print(f"[native-stage] PostgreSQL archive received {total // (1024 * 1024)} MiB",
                          flush=True)
                    next_report += 32 * 1024 * 1024
        if digest(part) != SHA256:
            raise NativeError("Downloaded PostgreSQL archive checksum mismatch.")
        os.replace(part, destination)
    finally:
        part.unlink(missing_ok=True)


def extract_verified(archive, destination):
    """Extract only the server distribution and its notices after verifying the pin."""
    archive, destination = Path(archive), Path(destination)
    if digest(archive) != SHA256:
        raise NativeError("PostgreSQL archive checksum mismatch.")
    # Do not use tempfile here. On Windows it creates a protected DACL without
    # an explicit user ACE, and os.replace() keeps it. When elevated, initdb
    # drops Administrators and then cannot load its DLLs (0xC0000135).
    # A plain mkdir() inherits the private installation directory's DACL.
    temporary = destination.parent / f".runtime-stage-{secrets.token_hex(8)}"
    temporary.mkdir()
    try:
        stage = temporary / "runtime"
        stage.mkdir()
        with zipfile.ZipFile(archive) as z:
            total = 0
            seen = set()
            for entry in z.infolist():
                name = entry.filename
                p = PurePosixPath(name)
                if ("\\" in entry.orig_filename or p.is_absolute() or ".." in p.parts or
                        any(":" in x for x in p.parts) or stat.S_ISLNK(entry.external_attr >> 16)):
                    raise NativeError("Unsafe PostgreSQL archive entry.")
                if len(p.parts) < 2 or p.parts[0] != "pgsql":
                    continue
                relative = PurePosixPath(*p.parts[1:])
                if relative.parts[0] not in {"bin", "lib", "share", "include"} and not (
                        len(relative.parts) == 1 and relative.name.lower().endswith((".txt", ".html"))):
                    continue
                key = str(relative).casefold()
                if key in seen:
                    raise NativeError("Duplicate PostgreSQL archive entry.")
                seen.add(key)
                total += entry.file_size
                if total > MAX_EXPANDED:
                    raise NativeError("PostgreSQL archive expands beyond the size limit.")
                target = stage.joinpath(*relative.parts)
                if entry.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with z.open(entry) as source, target.open("xb") as output:
                        shutil.copyfileobj(source, output)
        for name in ("postgres.exe", "initdb.exe", "pg_ctl.exe", "pg_controldata.exe"):
            if not (stage / "bin" / name).is_file():
                raise NativeError("PostgreSQL archive is missing required programs.")
        if destination.exists():
            raise NativeError("Runtime already exists; it will not be replaced.")
        os.replace(stage, destination)
    finally:
        shutil.rmtree(temporary, ignore_errors=True)


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def current_user_sid():
    """Resolve the token user rather than relying on the token's default owner."""
    try:
        who = subprocess.run(["whoami.exe", "/user", "/fo", "csv", "/nh"],
                             capture_output=True, text=True, check=True, timeout=15)
        sid = next(csv.reader(who.stdout.splitlines()))[1]
    except (OSError, subprocess.SubprocessError, StopIteration, IndexError):
        raise NativeError("Could not verify the current Windows identity.") from None
    if not re.fullmatch(r"S-1-(?:5-21|12-1)(?:-[0-9]+)+", sid):
        raise NativeError("Cannot establish the current Windows user identity.")
    return sid


def create_private_home(path):
    """Create a new directory with a protected DACL. Never change an existing DACL."""
    path = Path(path)
    sid = current_user_sid()
    if path.exists():
        # Existing directories must already have an explicitly protected DACL.
        script = (
            "$ErrorActionPreference='Stop'; "
            "$acl=Get-Acl -LiteralPath $env:XACIONA_ACL_PATH; "
            "$allowed=@($env:XACIONA_ACL_SID,'S-1-5-18','S-1-5-32-544'); "
            "$bad=@($acl.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier]) | "
            "Where-Object {$_.AccessControlType -eq 'Allow' -and "
            "$_.IdentityReference.Value -notin $allowed}); "
            "if (!$acl.AreAccessRulesProtected -or $bad.Count) {exit 1}"
        )
        ps = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0"
        env = dict(os.environ, XACIONA_ACL_PATH=str(path), XACIONA_ACL_SID=sid,
                   PSModulePath=str(ps / "Modules"))
        try:
            check = subprocess.run([str(ps / "powershell.exe"), "-NoProfile", "-NonInteractive", "-Command", script],
                                   env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        except subprocess.TimeoutExpired:
            raise NativeError("Private directory permission verification timed out.") from None
        if check.returncode:
            raise NativeError("Existing native directory must have a protected user/SYSTEM/Administrators DACL.")
        return

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [("length", wintypes.DWORD), ("descriptor", ctypes.c_void_p),
                    ("inherit", wintypes.BOOL)]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    descriptor = ctypes.c_void_p()
    sddl = f"D:P(A;OICI;FA;;;{sid})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, 1, ctypes.byref(descriptor), None):
        raise NativeError("Could not construct the private directory security descriptor.")
    kernel.CreateDirectoryW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(SecurityAttributes)]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    try:
        attrs = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
        if not kernel.CreateDirectoryW(str(path), ctypes.byref(attrs)):
            raise NativeError("Could not create the protected native installation directory.")
    finally:
        kernel.LocalFree(descriptor)


def dpapi(data, *, decrypt=False):
    if os.name != "nt":
        raise NativeError("Windows CurrentUser DPAPI is required.")
    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source, result = _Blob(len(data), buf), _Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    fn = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    fn.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p,
                   ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    fn.restype = wintypes.BOOL
    if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise NativeError("CurrentUser DPAPI failed; use the original Windows profile.")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        kernel.LocalFree.argtypes = [ctypes.c_void_p]
        kernel.LocalFree.restype = ctypes.c_void_p
        kernel.LocalFree(result.data)


def credentials(path, *, create=False):
    path = Path(path)
    reject_links(path)
    if not path.exists():
        if not create:
            raise NativeError("Protected credentials are missing; restore the matching DPAPI bundle.")
        values = {name: secrets.token_urlsafe(48) for name in ("admin", "migrator", "app")}
        write_new(path, dpapi(json.dumps(values).encode()))
    try:
        values = json.loads(dpapi(path.read_bytes(), decrypt=True))
        if set(values) != {"admin", "migrator", "app"} or not all(
                isinstance(v, str) and len(v) >= 32 for v in values.values()):
            raise ValueError()
        return values
    except (ValueError, TypeError):
        raise NativeError("Invalid protected credential bundle.") from None


def create_tls(directory):
    """Generate a new CA in memory; its private key is never persisted."""
    from datetime import datetime, timedelta, timezone
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID
    directory = Path(directory)
    paths = [directory / n for n in ("ca.pem", "server.pem", "server.key")]
    if any(p.exists() for p in paths):
        if not all(p.is_file() for p in paths):
            raise NativeError("Incomplete TLS material; restore it before continuing.")
        return
    now = datetime.now(timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "XACIONA private CA")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)
          .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=3650))
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .sign(ca_key, hashes.SHA256()))
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    cert = (x509.CertificateBuilder().subject_name(x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])).issuer_name(ca_name)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=825))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"),
            x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(ca_key, hashes.SHA256()))
    pem = serialization.Encoding.PEM
    write_new(paths[0], ca.public_bytes(pem))
    write_new(paths[1], cert.public_bytes(pem))
    write_new(paths[2], key.private_bytes(pem, serialization.PrivateFormat.TraditionalOpenSSL,
                                         serialization.NoEncryption()))


def pg_command(runtime, name, *args, input_text=None, timeout=90):
    """Never forward subprocess output, which may contain sensitive diagnostics."""
    try:
        env = pg_environment(runtime)
        binary_dir = Path(runtime).absolute() / "bin"
        if name == "pg_ctl" and args != ("--version",):
            # A Windows postmaster can inherit pipe handles from pg_ctl and keep
            # communicate() blocked after pg_ctl exits, even with a log path.
            return subprocess.run([str(binary_dir / (name + ".exe")), *map(str, args)],
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=timeout, env=env, cwd=binary_dir,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return subprocess.run([str(binary_dir / (name + ".exe")), *map(str, args)],
                              input=input_text, text=True, capture_output=True, timeout=timeout, env=env, cwd=binary_dir,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        raise NativeError(f"Private PostgreSQL {name} could not complete.") from None


def initdb_diagnostic(stream, password):
    """Classify bounded output using fixed messages, never echo arbitrary child output."""
    stream.seek(0)
    text = stream.read(16384).decode("utf-8", errors="replace").replace(password, "[redacted]").lower()
    signals = (
        ("permission denied", "permission denied"),
        ("access is denied", "access denied"),
        ("could not create", "could not create a required file or directory"),
        ("could not open", "could not open a required file"),
        ("already exists", "destination already exists"),
        ("could not find", "required file or executable not found"),
        ("fatal", "fatal initialization error"),
        ("error", "initialization error"),
    )
    return next((label for phrase, label in signals if phrase in text), "no recognized diagnostic")


def initdb_failure(code, stdout, stderr, password, started, launch=None):
    out = initdb_diagnostic(stdout, password)
    err = initdb_diagnostic(stderr, password)
    diagnostic_report("initdb-failure.json", {
        "executable": "runtime/bin/initdb.exe", "version": VERSION, "exit": code,
        "status": f"0x{code & 0xffffffff:08X}", "elapsed_seconds": round(time.monotonic() - started, 3),
          "dependency_preflight": "passed before cluster initialization", "stdout": out, "stderr": err,
          "launch": launch or {},
    })
    return NativeError(f"Private runtime/bin/initdb.exe exited {exit_status(code)}; stdout: {out}; stderr: {err}. "
                       "Preserve the incomplete cluster.")


def initdb_with_password(runtime, cluster, password):
    """Hand off the password over a bounded local pipe and contain initdb's children."""
    from deployment.windows_initdb_pipe import PasswordPipe
    from deployment.windows_process import owned_process
    from deployment.native_stages import stage

    name = r"\\.\pipe\xaciona-init-" + secrets.token_hex(24)
    started = time.monotonic()
    deadline = started + 120
    pipe = None
    env = pg_environment(runtime)
    # Report only known directory roles. Never serialize the inherited environment
    # or the command line, which contains the private password pipe name.
    launch = {
        "executable": "<runtime>/bin/initdb.exe",
        "working_directory": "<runtime>/bin",
        "path": ["<runtime>/bin", "<windows>/System32", "<windows>", "<runtime>/lib"],
        "system32_available": (Path(os.environ["SystemRoot"]) / "System32").is_dir(),
        "creation_flags": "CREATE_NO_WINDOW",
        "job_object": True,
        "parent_pid": os.getpid(),
    }
    try:
        args = [str(Path(runtime).absolute() / "bin/initdb.exe"), "-D", str(cluster), "-U", "postgres",
                "--auth=scram-sha-256", "--pwfile=" + name, "--locale=C", "--encoding=UTF8"]
        # Files avoid inherited pipe handles keeping communicate() blocked.
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            pipe = PasswordPipe(name, current_user_sid())
            with owned_process(args, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                      cwd=str(Path(runtime).absolute() / "bin"), env=env,
                    creationflags=subprocess.CREATE_NO_WINDOW) as process:
                launch["pid"] = process.pid
                try:
                    with stage("PostgreSQL initialization password handoff"):
                        pipe.send(password, process, deadline)
                    with stage("PostgreSQL initdb completion"):
                        code = process.wait(timeout=max(0.01, deadline - time.monotonic()))
                except OSError:
                    code = process.poll()
                    if code is not None:
                            raise initdb_failure(code, stdout, stderr, password, started, launch) from None
                    raise
            if code:
                raise initdb_failure(code, stdout, stderr, password, started, launch)
            return subprocess.CompletedProcess(args, code)
    except (OSError, subprocess.TimeoutExpired) as exc:
        if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
            raise NativeError("Private initdb timed out; preserve the incomplete cluster.") from None
        raise NativeError(f"Private initdb initialization failed: {exc} Preserve the incomplete cluster.") from None
    finally:
        if pipe is not None:
            pipe.close()
