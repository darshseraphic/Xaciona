"""Per-user Windows PostgreSQL lifecycle and XACIONA bootstrap.

Only the installation named by its local marker may be controlled. No Windows
services, external databases, legacy SQLite files or existing keys are used.
"""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
import time
import uuid

from deployment import windows_native_runtime as rt
from deployment.native_stages import stage

REPO = Path(__file__).resolve().parents[1]
MARKER = "installation.json"


def installation_path():
    raw = os.environ.get("XACIONA_NATIVE_HOME")
    if raw:
        path = Path(raw)
        if not path.is_absolute():
            raise rt.NativeError("XACIONA_NATIVE_HOME must be an absolute path.")
    else:
        local = os.environ.get("LOCALAPPDATA")
        if not local:
            raise rt.NativeError("LOCALAPPDATA is required for the native installation.")
        path = Path(local) / "XACIONA" / "native-postgresql"
    path = path.absolute()
    rt.reject_links(path)
    if path == REPO or REPO in path.parents or path in REPO.parents or path == Path(path.anchor):
        raise rt.NativeError("Native storage must be outside the repository and its ancestors.")
    return path


def read_marker(home):
    path = home / MARKER
    rt.reject_links(path)
    if not path.is_file():
        raise rt.NativeError("Installation marker is missing; existing files will be preserved.")
    try:
        marker = json.loads(path.read_text(encoding="utf-8"))
        if (marker["format"] != 1 or marker["home"] != str(home) or
                marker["repo"] != str(REPO) or marker["archive_sha256"] != rt.SHA256 or
                not 1024 <= marker["port"] <= 65535 or marker["port"] == 5432):
            raise ValueError()
        uuid.UUID(marker["id"])
        return marker
    except (KeyError, TypeError, ValueError, OSError):
        raise rt.NativeError("Installation marker conflicts with this checkout or is invalid.") from None


def choose_port():
    for _ in range(20):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            if port != 5432:
                return port
    raise rt.NativeError("Could not select a private loopback port.")


def initialize_home(home):
    rt.reject_links(home)
    home.parent.mkdir(parents=True, exist_ok=True)
    rt.create_private_home(home)
    if (home / MARKER).exists():
        return read_marker(home)
    if any(home.iterdir()):
        raise rt.NativeError("Unrecognized nonempty installation directory; choose a separate location.")
    marker = dict(format=1, id=str(uuid.uuid4()), home=str(home), repo=str(REPO),
                  port=choose_port(), archive_sha256=rt.SHA256, phase="new")
    rt.write_json(home / MARKER, marker)
    return marker


@contextmanager
def instance_lock(home):
    import msvcrt
    path = home / "instance.lock"
    rt.reject_links(path)
    with path.open("a+b") as stream:
        if stream.seek(0, 2) == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise rt.NativeError("This installation is already managed by another process.") from None
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def layout(home):
    paths = {name: home / name for name in
             ("runtime", "cluster", "application", "credentials", "tls", "logs", "downloads")}
    for path in paths.values():
        rt.reject_links(path)
    return paths


def runtime_install(home, paths, *, allow_install=True):
    runtime = paths["runtime"]
    manifest = home / "runtime-files.json"
    if not runtime.exists():
        if not allow_install:
            raise rt.NativeError("Private runtime is missing; no process will be controlled.")
        paths["downloads"].mkdir(exist_ok=True)
        archive = paths["downloads"] / "postgresql.zip"
        print("Downloading and verifying the private PostgreSQL runtime...", flush=True)
        offline = os.environ.get("XACIONA_NATIVE_ARCHIVE")
        if offline:
            import shutil
            source = Path(offline)
            if not source.is_absolute() or rt.digest(source) != rt.SHA256:
                raise rt.NativeError("Offline PostgreSQL archive checksum mismatch.")
            if not archive.exists():
                shutil.copyfile(source, archive)
        with stage("PostgreSQL archive download and verification"):
            rt.download(archive)
        with stage("PostgreSQL runtime extraction"):
            rt.extract_verified(archive, runtime)
        with stage("PostgreSQL runtime manifest"):
            files = runtime_hashes(runtime)
        rt.write_json(manifest, files)
    if not manifest.is_file():
        raise rt.NativeError("Runtime manifest is missing; preserve the installation for recovery.")
    expected = json.loads(manifest.read_text(encoding="utf-8"))
    with stage("PostgreSQL runtime integrity verification"):
        actual = runtime_hashes(runtime)
    if not expected or actual != expected:
        raise rt.NativeError("Private PostgreSQL runtime failed integrity verification.")
    result = rt.pg_command(runtime, "postgres", "--version")
    if result.returncode or not result.stdout.strip().endswith(" " + rt.VERSION):
        raise rt.NativeError("Unexpected private PostgreSQL version.")


def runtime_hashes(runtime):
    import stat
    files = {}
    for root, dirs, names in os.walk(runtime, followlinks=False):
        for name in dirs + names:
            path = Path(root) / name
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise rt.NativeError("Runtime contains a reparse point.")
        for name in names:
            path = Path(root) / name
            files[path.relative_to(runtime).as_posix()] = rt.digest(path)
    return files


def control_identity(paths):
    result = rt.pg_command(paths["runtime"], "pg_controldata", "-D", paths["cluster"])
    for line in result.stdout.splitlines():
        if line.startswith("Database system identifier:"):
            return line.split(":", 1)[1].strip()
    raise rt.NativeError("Cannot establish the private cluster system identifier.")


def initialize_cluster(home, paths, marker, creds):
    cluster = paths["cluster"]
    if (cluster / "PG_VERSION").exists():
        if not marker.get("system_identifier") or control_identity(paths) != marker["system_identifier"]:
            raise rt.NativeError("Cluster identity is missing or changed; restore matching metadata.")
        return
    if marker.get("system_identifier") or (cluster.exists() and any(cluster.iterdir())):
        raise rt.NativeError("Incomplete or conflicting cluster; preserve it and restore from backup.")
    cluster.mkdir(exist_ok=True)
    print("Initializing the private PostgreSQL cluster...", flush=True)
    with stage("PostgreSQL cluster initialization"):
        result = rt.initdb_with_password(paths["runtime"], cluster, creds["admin"])
        if result.returncode:
            raise rt.NativeError(f"Private initdb failed (exit {result.returncode}). "
                                 "Preserve the incomplete cluster for recovery.")
    system_identifier = control_identity(paths)
    # Only edit the just-created cluster. Existing cluster configuration is never replaced.
    def pgpath(path):
        return str(path).replace("\\", "/").replace("'", "''")
    with (cluster / "postgresql.conf").open("a", encoding="utf-8") as conf:
        conf.write("\n# XACIONA private instance\n"
                   "listen_addresses = '127.0.0.1'\n"
                   f"port = {marker['port']}\n"
                   "ssl = on\n"
                   f"ssl_cert_file = '{pgpath(paths['tls'] / 'server.pem')}'\n"
                   f"ssl_key_file = '{pgpath(paths['tls'] / 'server.key')}'\n"
                   "password_encryption = 'scram-sha-256'\n"
                   "log_statement = 'none'\nlog_min_error_statement = panic\n")
    (cluster / "pg_hba.conf").write_text(
        "hostssl all all 127.0.0.1/32 scram-sha-256\n"
        "host all all 0.0.0.0/0 reject\nhost all all ::/0 reject\n", encoding="ascii")
    marker["system_identifier"] = system_identifier
    marker["phase"] = "cluster-initialized"
    rt.write_json(home / MARKER, marker)


def verify_server_configuration(paths, marker):
    """Check effective settings before starting any postmaster."""
    import ntpath
    expected = {
        "port": str(marker["port"]), "listen_addresses": "127.0.0.1", "ssl": "on",
        "ssl_cert_file": str(paths["tls"] / "server.pem"),
        "ssl_key_file": str(paths["tls"] / "server.key"),
    }
    if control_identity(paths) != marker.get("system_identifier"):
        raise rt.NativeError("Private cluster identity changed.")
    for setting, value in expected.items():
        try:
            # PostgreSQL permits read-only -C under an elevated Windows token
            # only when -C is the first argument.
            result = rt.pg_command(paths["runtime"], "postgres", "-C", setting, "-D", paths["cluster"])
        except rt.NativeError:
            raise rt.NativeError(f"Could not inspect private PostgreSQL setting {setting}. "
                                 "Preserve the installation and check the local PostgreSQL logs.") from None
        if result.returncode:
            raise rt.NativeError(f"Could not inspect private PostgreSQL setting {setting} "
                                 f"(exit {result.returncode}). Preserve the installation and check its configuration.")
        actual = result.stdout.strip()
        if setting in ("ssl_cert_file", "ssl_key_file"):
            # PostgreSQL may normalize Windows path separators and drive casing.
            matches = ntpath.normcase(ntpath.normpath(actual)) == ntpath.normcase(ntpath.normpath(value))
        else:
            matches = actual == value
        if not matches:
            raise rt.NativeError(f"Private PostgreSQL setting {setting} differs from the installation manifest. "
                                 "Preserve the cluster; no configuration was changed.")


def pg_opts(paths, marker, creds, database="postgres"):
    return dict(host="127.0.0.1", hostaddr="127.0.0.1", port=marker["port"], dbname=database, user="postgres",
                password=creds["admin"], sslmode="verify-full", gssencmode="disable",
                sslrootcert=str(paths["tls"] / "ca.pem"), connect_timeout=3)


def verify_connection(paths, marker, creds, database="postgres"):
    import psycopg
    with psycopg.connect(**pg_opts(paths, marker, creds, database), autocommit=True) as conn:
        row = conn.execute("SELECT system_identifier::text, current_setting('data_directory'), "
            "current_setting('port'), current_database(), session_user, "
            "(SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()) FROM pg_control_system()").fetchone()
        if (not row or row[0] != marker["system_identifier"] or
                Path(row[1]).resolve() != paths["cluster"].resolve() or
                row[2:] != (str(marker["port"]), database, "postgres", True)):
            raise rt.NativeError("Connected database does not match the private cluster identity.")


def postmaster_pid(paths):
    """Return only a verified private postmaster PID; reject foreign PID reuse."""
    import psutil
    pidfile = paths["cluster"] / "postmaster.pid"
    rt.reject_links(pidfile)
    if not pidfile.exists():
        return None
    try:
        lines = pidfile.read_text(encoding="utf-8").splitlines()
        pid = int(lines[0])
        if pid <= 0 or Path(lines[1]).resolve() != paths["cluster"].resolve():
            raise ValueError()
        process = psutil.Process(pid)
        if Path(process.exe()).resolve() != (paths["runtime"] / "bin" / "postgres.exe").resolve():
            raise ValueError()
        args = process.cmdline()
        if "-D" not in args or Path(args[args.index("-D") + 1]).resolve() != paths["cluster"].resolve():
            raise ValueError()
        return pid
    except psutil.NoSuchProcess:
        return None
    except (ValueError, IndexError, OSError, psutil.Error):
        raise rt.NativeError("Unverified postmaster PID; no process will be controlled.") from None


def start_pg(paths, marker, creds):
    with stage("PostgreSQL configuration verification"):
        verify_server_configuration(paths, marker)
    running = postmaster_pid(paths)
    if not running:
        with stage("PostgreSQL startup"):
            result = rt.pg_command(paths["runtime"], "pg_ctl", "-D", paths["cluster"], "-l",
                                   paths["logs"] / "postgres.log", "-w", "-t", "45", "start", timeout=60)
            if result.returncode:
                raise rt.NativeError(f"Private PostgreSQL failed to start (exit {result.returncode}); "
                                     "inspect its local log.")
    try:
        with stage("PostgreSQL readiness and TLS identity"):
            verify_connection(paths, marker, creds)
    except Exception:
        # A foreign listener must never be accepted or stopped.
        raise rt.NativeError("Private PostgreSQL identity or verified TLS check failed.") from None


def stop_pg(paths, marker, creds):
    if not postmaster_pid(paths):
        return
    verify_connection(paths, marker, creds)
    with stage("PostgreSQL shutdown"):
        result = rt.pg_command(paths["runtime"], "pg_ctl", "-D", paths["cluster"],
                               "-m", "fast", "-w", "-t", "45", "stop", timeout=60)
        if result.returncode:
            raise rt.NativeError(f"Private PostgreSQL did not stop cleanly (exit {result.returncode}).")


@contextmanager
def protect_shutdown():
    """Do not interrupt the verified private database shutdown with a second Ctrl+C."""
    import signal
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)


@contextmanager
def application_environment(paths, marker, creds, role="app"):
    # Discard inherited database settings, including credential file aliases.
    previous = os.environ.copy()
    for name in list(os.environ):
        if name.startswith(("XACIONA_DB_", "DATABASE_", "PG")):
            del os.environ[name]
    os.environ.update({
        "XACIONA_DB_BACKEND": "postgresql", "XACIONA_DB_HOST": "127.0.0.1",
        "XACIONA_DB_PORT": str(marker["port"]), "XACIONA_DB_NAME": "xaciona",
        "XACIONA_DB_USER": "xaciona_" + role, "XACIONA_DB_PASSWORD": creds[role],
        "XACIONA_DB_SSL_MODE": "verify-full", "XACIONA_DB_SSL_ROOT_CERT": str(paths["tls"] / "ca.pem"),
        "XACIONA_PROVISION_EXTERNAL": "approved",
        "XACIONA_POSTGRES_DATA": str(paths["application"]),
        "XACIONACHAT_DATA": str(paths["application"]),
    })
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(previous)


def provision(paths, marker, creds):
    import psycopg
    from psycopg import sql
    verify_connection(paths, marker, creds)
    with stage("Application database creation and identity check"), psycopg.connect(
            **pg_opts(paths, marker, creds), autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname='xaciona'").fetchone()
        if not exists and marker.get("phase") == "ready":
            raise rt.NativeError("The established application database is missing; restore matching state.")
        if not exists:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier("xaciona")))
        if marker.get("phase") == "ready":
            roles = conn.execute("SELECT count(*) FROM pg_roles WHERE rolname IN "
                "('xaciona_owner','xaciona_migrator','xaciona_app')").fetchone()[0]
            if roles != 3:
                raise rt.NativeError("Established database roles are missing; restore matching state.")
            with psycopg.connect(**pg_opts(paths, marker, creds, "xaciona")) as db:
                if not db.execute("SELECT 1 FROM pg_namespace WHERE nspname='xaciona'").fetchone():
                    raise rt.NativeError("Established application schema is missing.")
    with application_environment(paths, marker, creds, "migrator"):
        from deployment import provision as provisioner
        # provision.DATA is evaluated at import; ensure it always matches this installation.
        provisioner.DATA = paths["application"]
        provisioner.main(creds)
    marker["phase"] = "ready"


def worker(home, command):
    """Keep migrator imports and global application settings out of the server."""
    marker = read_marker(home)
    paths = layout(home)
    creds = rt.credentials(paths["credentials"] / "database.dpapi")
    verify_connection(paths, marker, creds)
    if command == "_provision":
        provision(paths, marker, creds)
    elif command == "_admin":
        with application_environment(paths, marker, creds, "migrator"):
            from deployment.create_admin import main as create_admin
            create_admin()
    elif command == "_needs_admin":
        import psycopg
        opts = pg_opts(paths, marker, creds, "xaciona")
        opts.update(user="xaciona_migrator", password=creds["migrator"])
        with psycopg.connect(**opts) as conn:
            conn.execute("SET LOCAL ROLE xaciona_owner")
            return 10 if conn.execute("SELECT count(*) FROM xaciona.users").fetchone()[0] == 0 else 0
    return 0


def run_worker(command):
    # File-backed capture avoids Windows pipe EOF waits on inherited handles.
    # Interactive administrator provisioning must retain the user's console.
    import tempfile
    if command == "_provision" and os.environ.get("XACIONA_NATIVE_STAGE_TRACE") == "1":
        # Trace output is restricted to fixed stage names and sanitized errors.
        try:
            result = subprocess.run([sys.executable, "-u", "-m", "deployment.windows_native", command],
                                    timeout=300)
        except subprocess.TimeoutExpired:
            raise rt.NativeError("Private schema provisioning timed out; preserve the cluster.") from None
        result.stderr = b""
    elif command == "_provision":
        with tempfile.TemporaryFile() as output:
            try:
                result = subprocess.run([sys.executable, "-m", "deployment.windows_native", command],
                                        stdout=output, stderr=output, timeout=300)
            except subprocess.TimeoutExpired:
                raise rt.NativeError("Private schema provisioning timed out; preserve the cluster.") from None
            output.seek(0)
            result.stderr = output.read(65536)
    else:
        try:
            result = subprocess.run([sys.executable, "-m", "deployment.windows_native", command],
                                    timeout=900 if command == "_admin" else 60)
        except subprocess.TimeoutExpired:
            operation = "Administrator provisioning" if command == "_admin" else "Private database verification"
            raise rt.NativeError(f"{operation} timed out; preserve the cluster.") from None
    if result.returncode and command == "_provision":
        # The worker emits only a sanitized diagnostic on failure.
        if result.stderr:
            print(result.stderr.decode("utf-8", errors="replace"), file=sys.stderr, end="")
        raise rt.NativeError("Private schema provisioning failed; preserve the cluster for recovery.")
    return result.returncode


def prepare(home, marker, paths):
    print("Checking private PostgreSQL installation...", flush=True)
    required = []
    if marker.get("system_identifier") or marker.get("credentials_created"):
        required.append(paths["credentials"] / "database.dpapi")
    if marker.get("system_identifier") or marker.get("tls_created"):
        required += [paths["tls"] / n for n in ("ca.pem", "server.pem", "server.key")]
    if marker.get("phase") == "ready":
        required += [paths["application"] / n for n in ("audit.key", "rate_limit.key", "totp.key")]
    if not all(p.is_file() and not p.is_symlink() for p in required):
        raise rt.NativeError("Matching credentials, TLS or application keys are missing; restore them.")
    for name in ("application", "credentials", "tls", "logs"):
        paths[name].mkdir(exist_ok=True)
    runtime_install(home, paths)
    credential_file = paths["credentials"] / "database.dpapi"
    # Never replace missing credentials after a cluster has been initialized.
    with stage("Protected database credential initialization"):
        creds = rt.credentials(credential_file, create=not marker.get("system_identifier")
                               and not paths["cluster"].exists())
    if not marker.get("credentials_created"):
        marker["credentials_created"] = True
        rt.write_json(home / MARKER, marker)
    with stage("PostgreSQL TLS initialization"):
        rt.create_tls(paths["tls"])
    if not marker.get("tls_created"):
        marker["tls_created"] = True
        rt.write_json(home / MARKER, marker)
    initialize_cluster(home, paths, marker, creds)
    return creds


def loopback_sockets(port):
    """Bind only loopback, exclusively, before starting the ASGI server."""
    import errno
    sockets = []
    try:
        for family, address in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
            sock = None
            try:
                sock = socket.socket(family, socket.SOCK_STREAM)
                if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                if family == socket.AF_INET6:
                    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                sock.bind((address, port))
                sock.listen(socket.SOMAXCONN)
                sockets.append(sock)
            except OSError as exc:
                if sock is not None:
                    sock.close()
                unsupported = {errno.EAFNOSUPPORT, errno.EADDRNOTAVAIL, 10047, 10049}
                if family == socket.AF_INET6 and (exc.errno in unsupported or getattr(exc, "winerror", None) in unsupported):
                    continue
                raise rt.NativeError("The HTTPS loopback port is unavailable. No other listener was changed.") from exc
        return sockets
    except BaseException:
        for sock in sockets:
            sock.close()
        raise


def lan_socket(address, port):
    """Bind one explicitly selected private interface, never a wildcard."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind((address, port))
        sock.listen(socket.SOMAXCONN)
        return sock
    except OSError:
        sock.close()
        raise rt.NativeError("The private LAN HTTPS port is unavailable.") from None


def serve(home, marker, paths, creds, *, no_browser=False, access=None, lan=None, tailnet=None, lan_mode=None):
    import asyncio
    import http.client
    import logging
    import uvicorn
    from deployment.serve import validate
    from deployment import windows_web_tls as web
    host, ca, cert, key = access
    port = int(os.environ.get("XACIONA_WEB_PORT", str(web.PORT)))
    if not 1 <= port <= 65535:
        raise rt.NativeError("XACIONA_WEB_PORT must be a valid TCP port.")
    if no_browser:
        print("Headless HTTPS mode. Browser trust is not required or changed.", flush=True)
    with application_environment(paths, marker, creds):
        allowed = ["xaciona.local", "xaciona.localhost", "localhost", "127.0.0.1"]
        if lan:
            allowed += [lan[0], lan[2]]
        if tailnet:
            allowed.append(tailnet[1])
        os.environ["XACIONA_ALLOWED_HOSTS"] = ",".join(allowed)
        # This launcher has no HTTP forwarding proxy. Ignore spoofable client headers.
        os.environ["XACIONA_TRUSTED_PROXY_CIDRS"] = ""
        validate()
        target = "app.main:app"
        wildcard = None
        from deployment import windows_wildcard as wild
        if wild.use_wildcard(home, lan_mode):
            from deployment import windows_wildcard as wild
            from app.main import app
            wildcard = wild.Policy()
            target = wildcard.wrap(app)
        if lan:
            from deployment import windows_lan
            from app.main import app
            target = windows_lan.restrict_app(app, lan[1])
        class LocalServer(uvicorn.Server):
            async def startup(self, sockets=None):
                await super().startup(sockets=[] if wildcard else sockets)
                if ingress and self.started:
                    ingress.start(self)

            async def shutdown(self, sockets=None):
                if ingress:
                    await ingress.close()
                if controller:
                    await controller.close()
                await super().shutdown(sockets=[] if wildcard else sockets)

        from app.ws_security import WS_MAX_MESSAGE_BYTES
        config = uvicorn.Config(target, host="0.0.0.0" if wildcard else "127.0.0.1",
            ws="websockets", ws_max_size=WS_MAX_MESSAGE_BYTES,
            port=port, ssl_certfile=str(cert), ssl_keyfile=str(key), proxy_headers=False,
            timeout_graceful_shutdown=45, log_level="warning", access_log=False)
        if wildcard:
            config.load()
            config.ssl.minimum_version = __import__("ssl").TLSVersion.TLSv1_2
        ingress = None
        server = LocalServer(config)
        log_handler = logging.FileHandler(paths["logs"] / "web-errors.log", encoding="utf-8")
        log_handler.setLevel(logging.WARNING)
        logging.getLogger("uvicorn.error").addHandler(log_handler)
        done = threading.Event()
        forwarding = []
        controller = None
        loop_holder = {}
        if lan_mode is not None:
            from deployment import windows_wildcard as wild
            if wildcard is None:
                wildcard_policy = wild.Policy()
            else:
                wildcard_policy = wildcard
            controller = wild.Controller(home, marker, port, lan_mode, wildcard_policy)
        request = home / "stop.request"
        request.unlink(missing_ok=True)
        def watch():
            next_network_check = time.monotonic() + 15
            while not done.wait(0.5):
                if request.exists():
                    server.should_exit = True
                    return
                if lan and time.monotonic() >= next_network_check:
                    from deployment import windows_lan
                    try:
                        unchanged = windows_lan.discover() == (lan[0], lan[1])
                    except (rt.NativeError, OSError, subprocess.SubprocessError):
                        unchanged = False
                    if not unchanged:
                        print("LAN network changed or is no longer Private. Stopping HTTPS safely. "
                              "Run --disable-lan, then --lan to refresh the certificate and firewall scope.",
                              file=sys.stderr, flush=True)
                        server.should_exit = True
                        return
                    next_network_check = time.monotonic() + 15
                if forwarding and forwarding[0].poll() is not None:
                    print("Tailscale forwarding stopped. Restart with --tailscale after checking the client.",
                          file=sys.stderr, flush=True)
                    forwarding.clear()
                if forwarding and time.monotonic() >= next_network_check:
                    from deployment import windows_tailscale as tail
                    try:
                        tail.verify_session(tailnet[0], tailnet[1], tailnet[3], port)
                    except (rt.NativeError, OSError, subprocess.SubprocessError):
                        tail.stop(forwarding.pop())
                        print("Tailscale configuration changed. Private forwarding stopped. Check the client before retrying.",
                              file=sys.stderr, flush=True)
                    next_network_check = time.monotonic() + 15
                try:
                    if not postmaster_pid(paths):
                        for delay in (1, 2, 4):
                            if done.wait(delay):
                                return
                            try:
                                start_pg(paths, marker, creds)
                                break
                            except rt.NativeError:
                                continue
                        else:
                            server.should_exit = True
                            return
                except rt.NativeError:
                    server.should_exit = True
                    return
        sockets = [wild.listener(port)] if wildcard else loopback_sockets(port)
        if wildcard:
            ingress = wild.Ingress(wildcard, sockets[0])
        if lan:
            try:
                sockets.append(lan_socket(lan[0], port))
            except BaseException:
                for sock in sockets:
                    sock.close()
                raise
        discovery = []
        ready_error = []
        thread = threading.Thread(target=watch, daemon=True)
        thread.start()
        def ready():
            deadline = time.monotonic() + 90
            while not done.wait(0.2) and time.monotonic() < deadline:
                if server.started:
                    try:
                        print("Waiting for application health check...", flush=True)
                        web.verify_health(port, host, ca)
                        if wildcard:
                            web.verify_health(port, "127.0.0.1", ca)
                        if lan:
                            web.verify_health(port, lan[0], ca, address=lan[0])
                            try:
                                discovery.extend(windows_lan.advertise(lan[0], lan[2], port))
                            except rt.NativeError as exc:
                                print(f"mDNS unavailable: {exc} Use the LAN IP URL.", file=sys.stderr, flush=True)
                        if tailnet:
                            from deployment import windows_tailscale as tail
                            forwarding.append(tail.start(tailnet[0], port))
                            web.verify_health(port, tailnet[1], ca, address=tailnet[3][0])
                        print("\n==================================================\n                 XACIONA IS READY\n==================================================", flush=True)
                        entry_scheme = "http" if wildcard else "https"
                        print(f"Application: {entry_scheme}://{lan[0] if lan else host}:{port}/\nDatabase: PostgreSQL {rt.VERSION}\nConnection: Secure HTTPS", flush=True)
                        if lan:
                            print(f"Host: {socket.gethostname()}\nLAN IP: {lan[0]}\nDevice URL: https://{lan[0]}:{port}/\n"
                                  f"Public CA: {lan[3]}\nCA SHA-256: {web.fingerprint(lan[3])}\n"
                                  "Install only this public CA on trusted devices after verifying its fingerprint.\n"
                                  "Stop XACIONA and run start.bat --disable-lan to remove the firewall rules.", flush=True)
                            if discovery:
                                names = windows_lan.verified_names(discovery[1], lan[0], port, ca)
                                for name in names:
                                    print(f"mDNS verified on host: https://{name}:{port}/ (other devices unverified)", flush=True)
                                if not names:
                                    print("mDNS could not be verified locally. Use the verified LAN IP URL.", flush=True)
                            try:
                                import qrcode
                                qr = qrcode.QRCode(border=2)
                                qr.add_data(f"https://{lan[0]}:{port}/")
                                qr.make(fit=True)
                                qr.print_ascii(invert=True)
                            except ImportError:
                                pass
                        elif tailnet:
                            print(f"Tailnet URL: https://{tailnet[1]}:{port}/\n"
                                  f"Public CA: {tailnet[2][0]}\nCA SHA-256: {web.fingerprint(tailnet[2][0])}\n"
                                  "Install the verified public CA on authorized tailnet devices. "
                                  "Client reachability requires a separate-device check. "
                                  "Stop XACIONA to close the forwarding session.", flush=True)
                            try:
                                import qrcode
                                qr = qrcode.QRCode(border=2)
                                qr.add_data(f"https://{tailnet[1]}:{port}/")
                                qr.make(fit=True)
                                qr.print_ascii(invert=True)
                            except ImportError:
                                pass
                        elif controller:
                            print(f"Host access: {entry_scheme}://{host}:{port}/\nLocal access: {entry_scheme}://127.0.0.1:{port}/", flush=True)
                            if wildcard:
                                print(f"IPv4 listener: 0.0.0.0:{port} (approved subnets only)\n"
                                      "LAN access is being checked in the background.", flush=True)
                            else:
                                print("LAN disabled. Listening on loopback only.", flush=True)
                        else:
                            from deployment import windows_lan as lan_module, windows_tailscale
                            try:
                                lan_module.discover()
                                lan_status = "Private network detected. Use start.bat --lan to enable access."
                            except (rt.NativeError, OSError, subprocess.SubprocessError):
                                lan_status = "No single eligible Windows Private network detected."
                            print(f"LAN access disabled. {lan_status}", flush=True)
                            print(f"Tailscale: {windows_tailscale.status()['state']}. "
                                  "Use start.bat --tailscale for authorized private access.", flush=True)
                        print("==================================================", flush=True)
                        if controller:
                            controller.start(loop_holder["loop"])
                    except (OSError, ValueError, http.client.HTTPException, rt.NativeError, subprocess.SubprocessError) as exc:
                        message = str(exc) if isinstance(exc, rt.NativeError) else "HTTPS health or network verification failed."
                        ready_error.append(message)
                        print(f"XACIONA: {message} See local logs and docs/WINDOWS-NATIVE-POSTGRESQL.md.", file=sys.stderr, flush=True)
                        server.should_exit = True
                        return
                    if not no_browser:
                        try:
                            web.launch_browser(lan[0] if lan else host, port, http_entry=bool(wildcard))
                        except rt.NativeError:
                            print("Could not open the browser. Open the verified URL shown above.", file=sys.stderr, flush=True)
                    return
            if not done.is_set():
                ready_error.append("Application health check timed out.")
                server.should_exit = True
        browser_thread = threading.Thread(target=ready, daemon=True)
        browser_thread.start()
        async def run_local():
            loop_holder["loop"] = asyncio.get_running_loop()
            try:
                await server.serve(sockets=[] if wildcard else sockets)
            finally:
                done.set()
                if ingress:
                    await ingress.close()
                if controller:
                    await controller.close()
        interrupted = False
        try:
            asyncio.run(run_local())
        except KeyboardInterrupt:
            interrupted = True
            print("Stopping XACIONA gracefully...", flush=True)
        finally:
            if discovery:
                for info in discovery[1]:
                    discovery[0].unregister_service(info)
                discovery[0].close()
            if forwarding:
                from deployment import windows_tailscale as tail
                tail.stop(forwarding[0])
            for sock in sockets:
                sock.close()
            done.set()
            thread.join(timeout=2)
            browser_thread.join(timeout=2)
            request.unlink(missing_ok=True)
            logging.getLogger("uvicorn.error").removeHandler(log_handler)
            log_handler.close()
        if ready_error:
            raise rt.NativeError(ready_error[0])
        if not server.started and not interrupted:
            raise rt.NativeError("Application startup failed; the private cluster will be stopped.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("start", "prepare", "status", "stop", "create-admin", "check",
                                             "web-trust", "web-untrust", "web-rotate", "web-status", "hosts-setup", "hosts-remove",
                                             "firefox-roots-enable", "firefox-roots-remove", "lan-disable",
                                             "network-diagnostics", "_provision", "_admin", "_needs_admin"))
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--web-localhost", action="store_true")
    parser.add_argument("--lan", action="store_true")
    parser.add_argument("--no-lan", action="store_true")
    parser.add_argument("--tailscale", action="store_true")
    args = parser.parse_args(argv)
    if (args.no_browser or args.web_localhost or args.lan or args.no_lan or args.tailscale) and args.command != "start":
        parser.error("Web launch options require start.")
    if sum((args.lan, args.no_lan, args.web_localhost, args.tailscale)) > 1:
        parser.error("Select only one web access mode.")
    if os.name != "nt":
        raise rt.NativeError("The native launcher requires Windows.")
    # libpq and PostgreSQL tools must never inherit a shared server, service
    # file, password, or startup option from the caller.
    for name in list(os.environ):
        if name.startswith(("PG", "DATABASE_", "XACIONA_DB_")):
            del os.environ[name]
    if args.command.startswith("hosts-"):
        from deployment import windows_hosts as hosts
        hosts.manage("add" if args.command == "hosts-setup" else "remove")
        print("XACIONA hosts operation completed.")
        return
    home = installation_path()
    if args.command == "network-diagnostics":
        from deployment import windows_network
        return windows_network.report(home)
    if args.command.startswith("_"):
        return worker(home, args.command)
    if args.command == "check":
        print("Native installation:", "present" if (home / MARKER).is_file() else "not installed")
        return
    if args.command in ("status", "stop", "create-admin", "web-trust", "web-untrust", "web-rotate",
                        "web-status") and not (home / MARKER).is_file():
        raise rt.NativeError("No native installation exists.")
    marker = initialize_home(home) if args.command in ("start", "prepare") else read_marker(home)
    rt.create_private_home(home)
    paths = layout(home)
    if args.command == "lan-disable":
        from deployment import windows_lan, windows_wildcard, windows_lan_auto
        with instance_lock(home):
            windows_lan_auto.preference(home, enabled=False)
            if not windows_wildcard.firewall(home, marker, [], check=True):
                windows_wildcard.firewall(home, marker, [])
            windows_lan.firewall("remove", home, marker)
        print("Managed LAN firewall rules removed. Normal startup remains loopback-only.")
        return
    if args.command.startswith("firefox-roots-"):
        from deployment import windows_firefox_roots as firefox
        with instance_lock(home):
            (firefox.enable if args.command.endswith("enable") else firefox.remove)(home)
        return
    if args.command.startswith("web-"):
        from deployment import windows_web_tls as web
        if args.command == "web-status":
            if not (home / "web-tls").exists():
                print("Web TLS has not been provisioned.")
            else:
                _, _, authority, _, _, _, _ = web._load(home)
                print("CurrentUser web CA trusted:", web.store_action(authority / "ca.cer", "check"))
            return
        with instance_lock(home):
            if args.command == "web-rotate":
                web.rotate(home)
                return
            if args.command == "web-untrust":
                _, _, authority, _, _, _, _ = web._load(home)
                cer = authority / "ca.cer"
            else:
                cer, _, _, _ = web.ensure(home)
            web.approve_store(cer, "add" if args.command == "web-trust" else "remove")
            print("CurrentUser web CA trust updated.")
            return
    if args.command == "status":
        print("Private PostgreSQL:", "running" if postmaster_pid(paths) else "stopped",
              "port", marker["port"], "phase", marker["phase"])
        return
    if args.command == "stop":
        try:
            with instance_lock(home):
                creds = rt.credentials(paths["credentials"] / "database.dpapi")
                runtime_install(home, paths, allow_install=False)
                stop_pg(paths, marker, creds)
                return
        except rt.NativeError as exc:
            if "already managed" not in str(exc):
                raise
        if not (home / "stop.request").exists():
            rt.write_new(home / "stop.request", b"stop")
        print("Requested graceful application shutdown.")
        return
    with instance_lock(home):
        if args.command == "create-admin":
            creds = rt.credentials(paths["credentials"] / "database.dpapi")
            runtime_install(home, paths)
        else:
            creds = prepare(home, marker, paths)
        try:
            access = None
            if args.command == "start" and not args.tailscale:
                from deployment import windows_web_tls as web
                if args.no_browser:
                    with stage("Web TLS initialization and validation"):
                        _, ca, cert, key = web.ensure(home)
                    access = (web.FALLBACK if args.web_localhost else web.PRIMARY, ca, cert, key)
                else:
                    access = web.prepare_access(home, fallback=args.web_localhost)
            print("Starting private PostgreSQL and verifying secure database connectivity...", flush=True)
            start_pg(paths, marker, creds)
            print("Database health and TLS verified.", flush=True)
            if args.command != "create-admin":
                print("Checking database roles and schema migrations...", flush=True)
                with stage("Database provisioning and migrations"):
                    run_worker("_provision")
                marker["phase"] = "ready"
                rt.write_json(home / MARKER, marker)
                with application_environment(paths, marker, creds):
                    from deployment.serve import validate
                    validate()
                print("Application role, schema and security storage verified.", flush=True)
            if args.command == "create-admin":
                if run_worker("_admin"):
                    raise rt.NativeError("Administrator provisioning failed.")
            elif args.command == "start":
                admin_status = run_worker("_needs_admin")
                if admin_status not in (0, 10):
                    raise rt.NativeError("Could not verify the initial administrator state.")
                if admin_status == 10:
                    if not sys.stdin.isatty() or run_worker("_admin"):
                        raise rt.NativeError("Create the first administrator with start.bat --create-admin.")
                lan_mode = None
                tailnet = None
                if not args.tailscale:
                    lan_mode = "explicit" if args.lan else "off" if args.no_lan else "auto"
                if args.tailscale:
                    from deployment import windows_tailscale as tail
                    tailnet = tail.prepare(home, int(os.environ.get("XACIONA_WEB_PORT", "8484")))
                    _, name, material, _ = tailnet
                    access = (name, material[1], material[2], material[3])
                print("Starting XACIONA web server...", flush=True)
                serve(home, marker, paths, creds, no_browser=args.no_browser, access=access,
                      tailnet=tailnet, lan_mode=lan_mode)
            else:
                print("Private PostgreSQL and application schema are ready.")
        finally:
            # Holding the exclusive manager lock establishes ownership of this
            # verified private cluster, including one left by an interrupted run.
            with protect_shutdown():
                stop_pg(paths, marker, creds)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except rt.NativeError as exc:
        print("XACIONA:", exc, file=sys.stderr)
        print("Check the local native-postgresql/logs directory and docs/WINDOWS-NATIVE-POSTGRESQL.md.", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("XACIONA startup cancelled.", file=sys.stderr)
        sys.exit(130)
    except Exception as exc:
        # Driver and subprocess errors can contain credentials or SQL literals.
        import traceback
        frames = traceback.extract_tb(exc.__traceback__)
        location = " > ".join(f"{Path(f.filename).name}:{f.lineno}" for f in frames[-5:])
        print(f"XACIONA native setup failed ({type(exc).__name__}, "
              f"SQLSTATE {getattr(exc, 'sqlstate', None)}, {location}). "
              "Preserve the installation and consult native recovery instructions.", file=sys.stderr)
        sys.exit(1)
