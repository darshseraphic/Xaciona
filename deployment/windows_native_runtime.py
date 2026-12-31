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
import stat
import subprocess
import tempfile
import threading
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
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        stage = Path(temporary) / "runtime"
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
                        import shutil
                        shutil.copyfileobj(source, output)
        for name in ("postgres.exe", "initdb.exe", "pg_ctl.exe", "pg_controldata.exe"):
            if not (stage / "bin" / name).is_file():
                raise NativeError("PostgreSQL archive is missing required programs.")
        if destination.exists():
            raise NativeError("Runtime already exists; it will not be replaced.")
        os.replace(stage, destination)


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def create_private_home(path):
    """Create a new directory with a protected DACL. Never change an existing DACL."""
    path = Path(path)
    try:
        who = subprocess.run(["whoami.exe", "/user", "/fo", "csv", "/nh"],
                             capture_output=True, text=True, check=True, timeout=15)
    except subprocess.SubprocessError:
        raise NativeError("Could not verify the current Windows identity.") from None
    sid = next(csv.reader(who.stdout.splitlines()))[1]
    if not sid.startswith(("S-1-5-21-", "S-1-12-1-")):
        raise NativeError("Cannot establish the current Windows user identity.")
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
        env = dict(os.environ, LC_ALL="C", LANG="C", LANGUAGE="C")
        if name == "pg_ctl":
            # A Windows postmaster can inherit pipe handles from pg_ctl and keep
            # communicate() blocked after pg_ctl exits, even with a log path.
            return subprocess.run([str(Path(runtime) / "bin" / (name + ".exe")), *map(str, args)],
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=timeout, env=env,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return subprocess.run([str(Path(runtime) / "bin" / (name + ".exe")), *map(str, args)],
                              input=input_text, text=True, capture_output=True, timeout=timeout, env=env,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        raise NativeError(f"Private PostgreSQL {name} could not complete.") from None


def initdb_with_password(runtime, cluster, password):
    """Supply initdb's password through a private, local, one-use named pipe.

    Windows initdb's console password prompt does not reliably read redirected
    stdin. No plaintext password file or command-line argument is created.
    """
    class SecurityAttributes(ctypes.Structure):
        _fields_ = [("length", wintypes.DWORD), ("descriptor", ctypes.c_void_p),
                    ("inherit", wintypes.BOOL)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    descriptor = ctypes.c_void_p()
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            "D:P(A;;GA;;;OW)(A;;GA;;;SY)(A;;GA;;;BA)", 1, ctypes.byref(descriptor), None):
        raise NativeError("Could not secure the initialization pipe.")
    kernel.CreateNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        ctypes.POINTER(SecurityAttributes)]
    kernel.CreateNamedPipeW.restype = wintypes.HANDLE
    kernel.ConnectNamedPipe.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    kernel.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                 ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    name = r"\\.\pipe\xaciona-init-" + secrets.token_hex(24)
    attributes = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
    try:
        # Outbound, first instance only, reject remote clients.
        handle = kernel.CreateNamedPipeW(name, 0x00000002 | 0x00080000, 0x00000008,
                                         1, 4096, 4096, 0, ctypes.byref(attributes))
    finally:
        kernel.LocalFree(descriptor)
    if handle == wintypes.HANDLE(-1).value:
        raise NativeError("Could not create the initialization pipe.")

    def send():
        connected = kernel.ConnectNamedPipe(handle, None)
        if not connected and ctypes.get_last_error() != 535:  # already connected
            return
        data = (password + "\n").encode("ascii")
        written = wintypes.DWORD()
        kernel.WriteFile(handle, data, len(data), ctypes.byref(written), None)

    thread = threading.Thread(target=send, daemon=True)
    thread.start()
    try:
        # initdb can launch a restricted child on Windows. Pipes inherited by
        # that child can otherwise keep communicate() waiting after a timeout.
        with tempfile.TemporaryFile() as output:
            try:
                result = subprocess.run([str(Path(runtime) / "bin/initdb.exe"), "-D", str(cluster),
                    "-U", "postgres", "--auth=scram-sha-256", "--pwfile=" + name,
                    "--locale=C", "--encoding=UTF8"], stdin=subprocess.DEVNULL,
                    stdout=output, stderr=output, timeout=120,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except subprocess.TimeoutExpired:
                raise NativeError("Private initdb timed out; preserve the incomplete cluster.") from None
            output.seek(0)
            result.stdout = output.read(65536).decode(errors="replace")
            return result
    finally:
        kernel.CloseHandle(handle)
        thread.join(timeout=2)
