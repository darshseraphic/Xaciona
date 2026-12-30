"""Run the new provisioner against a fresh private PostgreSQL 18 cluster.

Requires --pg-bin. Never accepts an existing database endpoint.
"""
import argparse
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
import os
from pathlib import Path
import secrets
import re
import socket
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pg-bin", type=Path, required=True)
    parser.add_argument("--pg92", action="store_true", help="Run the PG-9.2 live tests on a fresh clone")
    args = parser.parse_args()
    suffix = ".exe" if os.name == "nt" else ""
    initdb, ctl = (str(args.pg_bin / (name + suffix)) for name in ("initdb", "pg_ctl"))
    version = subprocess.check_output([initdb, "--version"], text=True)
    if " 18." not in version:
        raise RuntimeError("PostgreSQL 18 required")
    with tempfile.TemporaryDirectory(prefix="xaciona-pg18-deploy-") as tmp:
        root = Path(tmp)
        cluster, data, state = root / "cluster", root / "data", root / "state"
        data.mkdir()
        for role in ("admin", "migrator", "app"):
            (state / role).mkdir(parents=True)
            (state / role / "password").write_text(secrets.token_urlsafe(48), encoding="utf-8")
        admin = (state / "admin/password").read_text(encoding="utf-8")
        pwfile = root / "init-password"
        pwfile.write_text(admin + "\n", encoding="utf-8")
        now = datetime.now(timezone.utc)
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=1))
                .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]), False)
                .sign(key, hashes.SHA256()))
        ca, private = root / "ca.crt", root / "server.key"
        ca.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        private.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        def command(argv):
            subprocess.run(argv, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
        command([initdb, "-D", str(cluster), "-U", "postgres", "--auth=scram-sha-256", "--pwfile", str(pwfile)])
        pwfile.unlink()
        (cluster / "server.crt").write_bytes(ca.read_bytes())
        (cluster / "server.key").write_bytes(private.read_bytes())
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with (cluster / "postgresql.conf").open("a", encoding="utf-8") as f:
            f.write("\nssl=on\nlisten_addresses='127.0.0.1'\n")
        command([ctl, "-D", str(cluster), "-l", str(root / "postgres.log"),
                 "-w", "start", "-o", f"-p {port}"])
        try:
            with psycopg.connect(host="127.0.0.1", port=port, dbname="postgres", user="postgres",
                    password=admin, sslmode="verify-full", sslrootcert=str(ca),
                    gssencmode="disable", autocommit=True) as conn:
                conn.execute("CREATE DATABASE xaciona")
            env = {k: v for k, v in os.environ.items()
                   if not k.upper().startswith(("XACIONA", "DATABASE_", "PG"))}
            env.update(XACIONA_DB_BACKEND="postgresql", XACIONA_DB_HOST="127.0.0.1",
                XACIONA_DB_PORT=str(port), XACIONA_DB_NAME="xaciona",
                XACIONA_DB_SSL_MODE="verify-full", XACIONA_DB_SSL_ROOT_CERT=str(ca),
                XACIONACHAT_DATA=str(data), XACIONA_PROVISION_EXTERNAL="approved",
                XACIONA_PROVISION_STATE=str(state))
            command_env = lambda argv: subprocess.run(argv, env=env, check=True, timeout=120)
            command_env([sys.executable, "-m", "deployment.provision"])
            command_env([sys.executable, "-m", "deployment.provision"])
            if args.pg92:
                # Clone only this newly provisioned, isolated database. The fixture
                # creates its own keys and security markers in the clone.
                from psycopg import sql
                target = f"xaciona_pg92_runtime_{uuid4().hex[:12]}_test"
                opts = dict(host="127.0.0.1", port=port, user="postgres", password=admin,
                            sslmode="verify-full", sslrootcert=str(ca), gssencmode="disable")
                with psycopg.connect(dbname="postgres", autocommit=True, **opts) as conn:
                    if conn.execute("SELECT current_database(), session_user").fetchone() != ("postgres", "postgres"):
                        raise RuntimeError("Unexpected disposable cluster identity")
                    conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE xaciona OWNER xaciona_owner")
                                 .format(sql.Identifier(target)))
                    conn.execute(sql.SQL("REVOKE CONNECT, TEMPORARY ON DATABASE {} FROM PUBLIC")
                                 .format(sql.Identifier(target)))
                    conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO xaciona_app, xaciona_migrator")
                                 .format(sql.Identifier(target)))
                with psycopg.connect(dbname=target, **opts) as conn:
                    if conn.execute("SELECT current_database(), session_user").fetchone() != (target, "postgres"):
                        raise RuntimeError("Unexpected disposable clone identity")
                    conn.execute("DELETE FROM xaciona.security_audit_chain_state")
                    conn.execute("DELETE FROM xaciona.security_audit_checkpoints")
                    conn.execute("DELETE FROM xaciona.security_state WHERE key IN ('audit_key_check','bootstrap_completed')")
                    conn.execute("DELETE FROM xaciona.server_settings WHERE key='rate_limit_key_check'")
                pgdata = root / "pg92-application"
                pgdata.mkdir()
                test_env = dict(env, XACIONA_DB_NAME=target, XACIONA_DB_USER="xaciona_app",
                    XACIONA_DB_PASSWORD_FILE=str(state / "app/password"), XACIONA_POSTGRES_DATA=str(pgdata),
                    XACIONACHAT_DATA=str(pgdata), XACIONA_PG92_MIGRATOR_PASSWORD=
                    (state / "migrator/password").read_text(encoding="utf-8"))
                subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                                "--basetemp", str(root / "pytest"), "tests/database/test_pg92_postgresql_runtime.py"],
                               env=test_env, check=True, timeout=300)
                return
            from app.security import hash_password
            test_password = secrets.token_urlsafe(24)
            with psycopg.connect(host="127.0.0.1", port=port, dbname="xaciona", user="xaciona_migrator",
                    password=(state / "migrator/password").read_text(encoding="utf-8"),
                    sslmode="verify-full", sslrootcert=str(ca), gssencmode="disable") as conn:
                conn.execute("SET LOCAL ROLE xaciona_owner")
                uid = conn.execute("INSERT INTO xaciona.users(username,display_name,password_hash,is_admin,created_at) "
                    "VALUES (%s,%s,%s,0,%s) RETURNING id",
                    ("ci_user", "CI", hash_password(test_password), int(time.time()))).fetchone()[0]
                gid = conn.execute("INSERT INTO xaciona.groups(name,kind,created_by,created_at) "
                    "VALUES ('General','chat',%s,%s) RETURNING id", (uid, int(time.time()))).fetchone()[0]
                conn.execute("INSERT INTO xaciona.members(group_id,user_id,role) VALUES (%s,%s,'admin')", (gid, uid))
                conn.execute("INSERT INTO xaciona.user_settings(user_id) VALUES (%s)", (uid,))
            env.update(XACIONA_DB_USER="xaciona_app", XACIONA_DB_PASSWORD_FILE=str(state / "app/password"))
            # Deliberately introduce one unsafe grant on this private database
            # and verify startup refuses it. Restore it before runtime testing.
            def set_test_delete_grant(grant):
                with psycopg.connect(host="127.0.0.1", port=port, dbname="xaciona",
                        user="xaciona_migrator", password=(state / "migrator/password").read_text(encoding="utf-8"),
                        sslmode="verify-full", sslrootcert=str(ca), gssencmode="disable") as conn:
                    if conn.execute("SELECT current_database(), session_user").fetchone() != ("xaciona", "xaciona_migrator"):
                        raise RuntimeError("Unexpected disposable privilege-test identity")
                    conn.execute("SET LOCAL ROLE xaciona_owner")
                    conn.execute("GRANT DELETE ON xaciona.join_requests TO xaciona_app" if grant else
                                 "REVOKE DELETE ON xaciona.join_requests FROM xaciona_app")
            set_test_delete_grant(True)
            try:
                rejected = subprocess.run([sys.executable, "-c", "from deployment.serve import validate; validate()"],
                    env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
                if rejected.returncode == 0:
                    raise RuntimeError("Startup accepted an unsafe account privilege")
            finally:
                set_test_delete_grant(False)
            command_env([sys.executable, "-c", "from deployment.serve import validate; validate()"])
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                http_port = sock.getsockname()[1]
            env["XACIONA_HTTP_PORT"] = str(http_port)
            env["XACIONA_DISABLE_BACKGROUND_MAINTENANCE"] = "true"
            import httpx
            base = f"http://127.0.0.1:{http_port}"
            log_path = root / "application.log"
            log = log_path.open("wb")
            process = subprocess.Popen([sys.executable, "-m", "deployment.serve"], env=env,
                                       stdout=log, stderr=log)
            try:
                with httpx.Client(base_url=base, headers={"Origin": base}, trust_env=False, timeout=10) as client:
                    for _ in range(100):
                        if process.poll() is not None:
                            log.flush()
                            text = log_path.read_text(encoding="utf-8", errors="replace")
                            errors = re.findall(r"(?m)^([A-Za-z_][\w.]*(?:Error|Exception)):", text)
                            frames = re.findall(r'File "([^"]+)", line (\d+)', text)
                            safe_frames = [(Path(file).name, line) for file, line in frames[-6:]]
                            raise RuntimeError(f"Application startup failed: {errors[-3:]} {safe_frames}")
                        try:
                            if client.get("/healthz").is_success:
                                break
                        except httpx.TransportError:
                            pass
                        time.sleep(0.2)
                    else:
                        raise RuntimeError("Application readiness timed out")
                    client.post("/api/login", json={"username": "ci_user", "password": test_password}).raise_for_status()
                    client.headers["X-Xaciona-CSRF"] = client.cookies["oc_csrf"]
                    client.get("/api/me").raise_for_status()
                    payload = b"disposable deployment test"
                    upload = client.post("/api/uploads", json={"group_id": gid, "name": "test.txt",
                                         "size": len(payload)})
                    if not upload.is_success:
                        raise RuntimeError(f"Synthetic upload rejected: {upload.status_code} {upload.json().get('code', '')} {upload.json().get('detail', '')}")
                    upload.raise_for_status()
                    upload_id = upload.json()["id"]
                    client.put(f"/api/uploads/{upload_id}?offset=0", content=payload).raise_for_status()
                    client.post(f"/api/uploads/{upload_id}/complete").raise_for_status()
                    response = client.get(f"/api/files/{upload_id}")
                    response.raise_for_status()
                    if response.content != payload:
                        raise RuntimeError("File integrity mismatch")
                    poll = client.post(f"/api/groups/{gid}/polls", json={"question": "Test", "options": ["A", "B", "C"]})
                    poll.raise_for_status()
                    command([ctl, "-D", str(cluster), "-m", "fast", "-w", "stop"])
                    command([ctl, "-D", str(cluster), "-l", str(root / "postgres.log"),
                             "-w", "start", "-o", f"-p {port}"])
                    for _ in range(40):
                        try:
                            if client.get("/api/me").is_success:
                                break
                        except httpx.TransportError:
                            pass
                        time.sleep(0.5)
                    else:
                        raise RuntimeError("Application pool did not reconnect")
            finally:
                process.terminate()
                process.wait(timeout=60)
                log.close()
            print("PostgreSQL 18 provisioning, startup, login, files, polls and pool reconnection passed.")
        finally:
            command([ctl, "-D", str(cluster), "-m", "fast", "-w", "stop"])


if __name__ == "__main__":
    main()
