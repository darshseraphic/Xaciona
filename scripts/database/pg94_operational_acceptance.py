from __future__ import annotations

"""PG-9.4 OA-2 through OA-6 operational acceptance evidence collector.

All database operations are constrained to loopback PostgreSQL staging databases
whose names begin with ``xaciona_pg``. SQL is read-only; the only writes are
local timestamped evidence reports and an explicitly configured synthetic alert
webhook request. This tool does not manage services, modify ACLs, rotate secrets,
create or delete databases, change configuration, or switch application backends.
"""

import argparse
import concurrent.futures
import hashlib
import json
import ntpath
import os
import re
import shutil
import socket
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
STAGES = ("OA2", "OA3", "OA4", "OA5", "OA6")
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name, str(default)).strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer between {minimum} and {maximum}.") from exc
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}.")
    return value


def env_float(name: str, default: float, minimum: float, maximum: float) -> float:
    raw = os.environ.get(name, str(default)).strip()
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number between {minimum} and {maximum}.") from exc
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}.")
    return value


def _app_setting(primary: str, alias: str, default: str) -> str:
    preferred = os.environ.get(primary, "").strip()
    if preferred:
        return preferred
    legacy = os.environ.get(alias, "").strip()
    return legacy if legacy else default


def app_pool_config() -> dict[str, int | float]:
    """Mirror the pool bounds accepted by app.database.config."""
    pool_max = int(_app_setting("XACIONA_DB_POOL_MAX", "DATABASE_POOL_MAX", "10"))
    config: dict[str, int | float] = {
        "pool_min": int(_app_setting("XACIONA_DB_POOL_MIN", "DATABASE_POOL_MIN", "2")),
        "pool_max": pool_max,
        "pool_timeout": float(_app_setting("XACIONA_DB_POOL_TIMEOUT", "DATABASE_POOL_TIMEOUT", "10")),
        "max_waiting": int(_app_setting("XACIONA_DB_POOL_MAX_WAITING", "DATABASE_POOL_MAX_WAITING", str(pool_max * 2))),
        "connect_timeout": int(_app_setting("XACIONA_DB_CONNECT_TIMEOUT", "DATABASE_CONNECT_TIMEOUT", "10")),
        "reconnect_timeout": float(_app_setting("XACIONA_DB_POOL_RECONNECT_TIMEOUT", "DATABASE_POOL_RECONNECT_TIMEOUT", "30")),
        "close_timeout": float(_app_setting("XACIONA_DB_POOL_CLOSE_TIMEOUT", "DATABASE_POOL_CLOSE_TIMEOUT", "5")),
        "max_lifetime": float(_app_setting("XACIONA_DB_POOL_MAX_LIFETIME", "DATABASE_POOL_MAX_LIFETIME", "3600")),
        "max_idle": float(_app_setting("XACIONA_DB_POOL_MAX_IDLE", "DATABASE_POOL_MAX_IDLE", "600")),
    }
    if not 0 <= int(config["pool_min"]) <= 1000:
        raise ValueError("XACIONA_DB_POOL_MIN must be between 0 and 1000.")
    if not 1 <= int(config["pool_max"]) <= 1000 or int(config["pool_min"]) > int(config["pool_max"]):
        raise ValueError("XACIONA_DB_POOL_MAX must be 1..1000 and not below the configured pool minimum.")
    if not 1 <= int(config["max_waiting"]) <= 10000:
        raise ValueError("XACIONA_DB_POOL_MAX_WAITING must be between 1 and 10000.")
    if not 1 <= int(config["connect_timeout"]) <= 300:
        raise ValueError("XACIONA_DB_CONNECT_TIMEOUT must be between 1 and 300.")
    for key, minimum, maximum in (("pool_timeout", 0.1, 300.0), ("reconnect_timeout", 0.1, 300.0), ("close_timeout", 0.1, 300.0), ("max_lifetime", 1.0, 604800.0), ("max_idle", 1.0, 86400.0)):
        value = float(config[key])
        if not minimum <= value <= maximum:
            raise ValueError(f"Configured {key} is outside the supported XACIONA pool range.")
    if float(config["max_idle"]) > float(config["max_lifetime"]):
        raise ValueError("XACIONA_DB_POOL_MAX_IDLE cannot be greater than XACIONA_DB_POOL_MAX_LIFETIME.")
    return config


def configured_sslmode() -> str:
    value = os.environ.get("PG94_DB_SSLMODE", "").strip() or _app_setting("XACIONA_DB_SSL_MODE", "DATABASE_SSL_MODE", "prefer").lower()
    allowed = {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}
    if value not in allowed:
        raise ValueError("PostgreSQL SSL mode is not one of the supported libpq modes.")
    return value


def safe_error(exc: BaseException) -> dict[str, str]:
    """Return a compact diagnostic with configured secrets removed."""
    message = str(exc)
    for key in ("PG94_DB_PASSWORD", "XACIONA_DB_PASSWORD", "DATABASE_PASSWORD", "PG94_ALERT_WEBHOOK_TOKEN"):
        secret = os.environ.get(key, "")
        if secret:
            message = message.replace(secret, "[REDACTED]")
    # Defensive redaction for accidental key/value and URI-style diagnostics.
    import re
    message = re.sub(r"(?i)(password|passwd|pwd)=([^\s;&]+)", r"\1=[REDACTED]", message)
    message = re.sub(r"(?i)(postgres(?:ql)?://[^:/@]+:)[^@/]+(@)", r"\1[REDACTED]\2", message)
    return {"type": type(exc).__name__, "message": message[:240]}


def outcome(name: str, status: str, detail: str, **evidence: Any) -> dict[str, Any]:
    return {"name": name, "status": status, "detail": detail, "evidence": evidence}


def is_low_disk(free_percent: float, warning_threshold_percent: float) -> bool:
    """Pure threshold predicate used by live monitoring and drill boundary checks."""
    return free_percent <= warning_threshold_percent


def overall_status(checks: list[dict[str, Any]]) -> str:
    statuses = {str(item.get("status", "BLOCKED")).upper() for item in checks}
    if "FAIL" in statuses:
        return "FAILED"
    if not statuses or statuses - {"PASS"}:
        return "INCOMPLETE"
    return "PASSED"


def report_root() -> Path:
    root = os.environ.get("PG94_REPORT_ROOT", "").strip()
    if root:
        return Path(root).expanduser().resolve()
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        return (Path(local) / "XACIONA" / "PG94-Reports").resolve()
    return (Path.cwd() / "artifacts" / "pg94-operational-acceptance").resolve()


def write_report(stage: str, payload: dict[str, Any], markdown: str | None = None) -> tuple[Path, Path]:
    directory = report_root() / stage
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
    base = f"PG94-{stage}-{stamp}"
    json_path = directory / f"{base}.json"
    md_path = directory / f"{base}.md"
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    if markdown is None:
        lines = [f"# PG-9.4 {stage} Operational Acceptance", "", f"- Generated UTC: `{payload.get('generated_utc')}`", f"- Status: **{payload.get('overall_status', 'UNKNOWN')}**", "", "## Checks", "", "| Check | Status | Detail |", "|---|---|---|"]
        items = payload.get("checks", []) or payload.get("drills", [])
        for item in items:
            detail = str(item.get("detail", "")).replace("|", "\\|").replace("\n", " ")
            label = item.get("name", item.get("drill", "Check"))
            lines.append(f"| {label} | **{item.get('status')}** | {detail} |")
        lines.extend(["", "## Safety", "", "- Database statements are read-only.", "- No service, ACL, credential, migration, database or backend configuration changes are performed.", "- OA-2 may send warning and critical synthetic alerts to the owner-approved test receiver.", ""])
        markdown = "\n".join(lines)
    md_path.write_text(markdown, encoding="utf-8")
    return json_path, md_path


def validate_target() -> tuple[str, int, str, str, str]:
    host = os.environ.get("PG94_DB_HOST", "127.0.0.1").strip()
    try:
        port = int(os.environ.get("PG94_DB_PORT", "5432"))
    except ValueError as exc:
        raise ValueError("PG94_DB_PORT must be an integer.") from exc
    database = os.environ.get("PG94_DB_NAME", "xaciona_pg42_test").strip()
    user = os.environ.get("PG94_DB_USER", "xaciona_app").strip()
    password = os.environ.get("PG94_DB_PASSWORD", "")
    if host.lower() not in LOCAL_HOSTS:
        raise RuntimeError("Refusing non-loopback PostgreSQL target; PG-9.4 acceptance is restricted to local staging.")
    if not 1 <= port <= 65535:
        raise ValueError("PG94_DB_PORT is outside the valid TCP port range.")
    if not database.lower().startswith("xaciona_pg") or any(token in database.lower() for token in ("prod", "production")):
        raise RuntimeError("Refusing database name; target must be a dedicated xaciona_pg* staging database.")
    if user != "xaciona_app":
        raise RuntimeError("PG-9.4 runtime checks must use the least-privileged xaciona_app identity.")
    if not password:
        raise RuntimeError("PG94_DB_PASSWORD is missing; supply the xaciona_app DPAPI credential through the launcher or process environment.")
    return host, port, database, user, password


def evidence_target() -> dict[str, Any]:
    """Return the validated, non-secret connection identity for report binding."""
    host = os.environ.get("PG94_DB_HOST", "127.0.0.1").strip().lower()
    database = os.environ.get("PG94_DB_NAME", "xaciona_pg42_test").strip()
    role = os.environ.get("PG94_DB_USER", "xaciona_app").strip()
    system_id = os.environ.get("PG94_DB_SYSTEM_IDENTIFIER", "").strip()
    try:
        port = int(os.environ.get("PG94_DB_PORT", "5432"))
    except ValueError:
        return {}
    if (host not in LOCAL_HOSTS or not 1 <= port <= 65535 or not database.lower().startswith("xaciona_pg")
            or any(token in database.lower() for token in ("prod", "production")) or role != "xaciona_app"
            or not system_id.isdecimal()):
        return {}
    return {"host": host, "port": port, "database": database, "role": role,
            "environment": "staging", "system_identifier": system_id}


def drill_provenance(target: dict, inputs: dict) -> dict:
    """Describe the permitted scope of each drill and its upstream evidence."""
    return {
        "DR-01": {"scope": "staging", "target": target, "input": inputs.get("OA2")},
        "DR-02": {"scope": "local_synthetic", "target": None},
        "DR-03": {"scope": "staging", "target": target, "input": inputs.get("OA4")},
        "DR-04": {"scope": "staging", "target": target, "input": inputs.get("OA2")},
        "DR-05": {"scope": "staging", "target": target, "input": inputs.get("OA3")},
        "DR-06": {"scope": "staging_backup", "target": target, "input": inputs.get("OA3")},
        "DR-07": {"scope": "host_and_synthetic", "target": target},
        "DR-08": {"scope": "staging_and_synthetic", "target": target},
    }


def evidence_time_valid(value: Any, now: datetime, max_age: int) -> bool:
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return bool(stamp.tzinfo and 0 <= (now - stamp).total_seconds() <= max_age)
    except (AttributeError, TypeError, ValueError, OverflowError):
        return False


def connect_db(*, sslmode: str | None = None, timeout: int = 5):
    expected = evidence_target().get("system_identifier")
    if not expected:
        raise RuntimeError("An owner-verified PostgreSQL cluster identifier is required.")
    host, port, database, user, password = validate_target()
    try:
        import psycopg  # type: ignore
    except ImportError as exc:
        raise RuntimeError("Psycopg 3 is unavailable in the selected Python environment.") from exc
    kwargs: dict[str, Any] = {
        "host": host,
        "port": port,
        "dbname": database,
        "user": user,
        "password": password,
        "connect_timeout": timeout,
        "autocommit": True,
        "application_name": "XACIONA-PG94-Operational-Acceptance",
    }
    selected_ssl = sslmode or configured_sslmode()
    kwargs["sslmode"] = selected_ssl
    if selected_ssl == "verify-full":
        kwargs["gssencmode"] = "disable"
    root_cert = os.environ.get("PG94_TLS_ROOT_CERT", "").strip()
    if root_cert:
        kwargs["sslrootcert"] = str(Path(root_cert).expanduser().resolve())
    conn = psycopg.connect(**kwargs)
    try:
        conn.execute("SET default_transaction_read_only = on")
        actual = conn.execute("SELECT system_identifier::text FROM pg_control_system()").fetchone()
        if not actual or actual[0] != expected:
            raise RuntimeError("PostgreSQL cluster identity does not match the approved target.")
        return conn
    except Exception:
        conn.close()
        raise


def _optional_snapshot_value(conn, name: str, sql: str, params: tuple[Any, ...] = ()) -> tuple[Any | None, dict[str, str] | None]:
    """Read one monitoring value without allowing a restricted setting to mask health."""
    try:
        row = conn.execute(sql, params).fetchone()
        return (row[0] if row else None), None
    except Exception as exc:
        return None, {
            "error_type": type(exc).__name__,
            "sqlstate": str(getattr(exc, "sqlstate", "") or "") or None,
        }


def _postgres_conf_value(raw: str) -> str:
    """Parse the scalar subset of PostgreSQL configuration values we consume.

    The parser deliberately returns only the requested path setting; it never
    copies arbitrary configuration lines into the acceptance report.
    """
    value = raw.strip()
    if not value:
        return ""
    if value[0] in {"'", '"'}:
        quote = value[0]
        result: list[str] = []
        index = 1
        while index < len(value):
            char = value[index]
            if char == quote:
                if index + 1 < len(value) and value[index + 1] == quote:
                    result.append(quote)
                    index += 2
                    continue
                break
            result.append(char)
            index += 1
        return "".join(result)
    return value.split()[0]


def _strip_postgres_conf_comment(line: str) -> str:
    quote: str | None = None
    index = 0
    while index < len(line):
        char = line[index]
        if quote:
            if char == quote:
                if index + 1 < len(line) and line[index + 1] == quote:
                    index += 2
                    continue
                quote = None
        elif char in {"'", '"'}:
            quote = char
        elif char == "#":
            return line[:index]
        index += 1
    return line


def _read_postgres_config_file(
    config_path: Path,
    settings: dict[str, str],
    visited: set[Path],
) -> None:
    """Read path/setting declarations and PostgreSQL include directives.

    Include directives are processed in place and include_dir entries in
    filename order, matching PostgreSQL's documented configuration ordering.
    Missing include_if_exists targets are ignored; malformed/unreadable files
    are left for host verification rather than guessed.
    """
    try:
        resolved = config_path.expanduser().resolve()
        if resolved in visited or not resolved.is_file():
            return
        visited.add(resolved)
        lines = resolved.read_text(encoding="utf-8", errors="replace").splitlines()
    except (OSError, RuntimeError):
        return

    for original in lines:
        line = _strip_postgres_conf_comment(original).strip()
        if not line or "=" not in line:
            continue
        key, raw = line.split("=", 1)
        key = key.strip().lower()
        value = _postgres_conf_value(raw)
        if key in {"include", "include_if_exists"} and value:
            include_path = Path(value)
            if not include_path.is_absolute():
                include_path = resolved.parent / include_path
            _read_postgres_config_file(include_path, settings, visited)
        elif key == "include_dir" and value:
            include_dir = Path(value)
            if not include_dir.is_absolute():
                include_dir = resolved.parent / include_dir
            try:
                for child in sorted(include_dir.glob("*.conf"), key=lambda item: item.name.lower()):
                    _read_postgres_config_file(child, settings, visited)
            except OSError:
                pass
        elif key in {"log_directory", "logging_collector", "log_destination", "log_filename", "log_rotation_age", "log_rotation_size"}:
            settings[key] = value


def resolve_postgresql_log_directory(data_directory: str | Path) -> dict[str, Any] | None:
    """Resolve PostgreSQL's effective log directory from host-side config files.

    This is a read-only fallback for deployments where xaciona_app correctly
    cannot read privileged ``pg_settings`` fields. PostgreSQL defaults a
    relative ``log_directory`` to ``log`` under the cluster data directory.
    ``postgresql.auto.conf`` is loaded after postgresql.conf, so it is applied
    last here as well. An unreadable or absent config is not treated as proof.
    """
    data_dir = Path(data_directory).expanduser()
    config_path = data_dir / "postgresql.conf"
    if not config_path.is_file():
        return None
    settings: dict[str, str] = {}
    _read_postgres_config_file(config_path, settings, set())
    auto_config = data_dir / "postgresql.auto.conf"
    if auto_config.is_file():
        _read_postgres_config_file(auto_config, settings, set())
    configured = settings.get("log_directory", "log") or "log"
    candidate = Path(configured).expanduser()
    if not candidate.is_absolute():
        candidate = data_dir / candidate
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError):
        resolved = candidate.absolute()
    return {
        "path": str(resolved),
        "source": "postgresql.conf/postgresql.auto.conf" if "log_directory" in settings else "postgresql_default_log_directory",
        "exists": resolved.is_dir(),
        "logging_collector": settings.get("logging_collector"),
        "log_filename": settings.get("log_filename"),
    }


def db_snapshot(conn) -> dict[str, Any]:
    """Collect a privilege-aware snapshot using independent read-only queries.

    PostgreSQL deliberately restricts some server settings and monitoring
    details from ordinary application roles. Those optional restrictions must
    not turn a successful SELECT 1 health check into a failed liveness check.
    The xaciona_app identity is never granted additional monitoring privileges
    by this collector.
    """
    identity = conn.execute(
        "SELECT current_database(), current_user, current_setting('server_version'), "
        "current_setting('transaction_read_only')"
    ).fetchone()
    snapshot: dict[str, Any] = {
        "database": identity[0],
        "user": identity[1],
        "server_version": identity[2],
        "transaction_read_only": str(identity[3]).lower() in {"on", "true", "1"},
        "system_identifier": conn.execute("SELECT system_identifier::text FROM pg_control_system()").fetchone()[0],
        "query_errors": {},
        "query_sources": {},
    }

    optional_queries = {
        "max_connections": ("SELECT current_setting('max_connections')::int", ()),
        "superuser_reserved_connections": ("SELECT current_setting('superuser_reserved_connections')::int", ()),
        "reserved_connections": ("SELECT COALESCE(NULLIF(current_setting('reserved_connections', true), '')::int, 0)", ()),
        "current_database_sessions": ("SELECT count(*)::int FROM pg_stat_activity WHERE datname = current_database()", ()),
        "current_cluster_sessions": ("SELECT count(*)::int FROM pg_stat_activity", ()),
    }
    for name, (sql, params) in optional_queries.items():
        value, error = _optional_snapshot_value(conn, name, sql, params)
        snapshot[name] = int(value) if value is not None else None
        snapshot["query_sources"][name] = "live_read_only_sql" if error is None else "unavailable"
        if error:
            snapshot["query_errors"][name] = error

    try:
        ssl = conn.execute(
            "SELECT ssl, version, cipher FROM pg_stat_ssl WHERE pid = pg_backend_pid()"
        ).fetchone()
        snapshot["ssl_in_use"] = bool(ssl[0]) if ssl else False
        snapshot["tls_version"] = ssl[1] if ssl else None
        snapshot["tls_cipher"] = ssl[2] if ssl else None
        snapshot["query_sources"]["tls_session"] = "current_backend_only"
    except Exception as exc:
        snapshot["ssl_in_use"] = None
        snapshot["tls_version"] = None
        snapshot["tls_cipher"] = None
        snapshot["query_errors"]["tls_session"] = {
            "error_type": type(exc).__name__,
            "sqlstate": str(getattr(exc, "sqlstate", "") or "") or None,
        }

    setting_names = (
        "data_directory", "log_directory", "logging_collector", "log_filename",
        "log_destination", "log_rotation_age", "log_rotation_size",
        "listen_addresses", "ssl", "password_encryption",
        "log_truncate_on_rotation",
    )
    for name in setting_names:
        value, error = _optional_snapshot_value(
            conn, name, "SELECT current_setting(%s, true)", (name,)
        )
        snapshot[name] = value
        snapshot["query_sources"][name] = "live_read_only_sql" if error is None else "unavailable"
        if error:
            snapshot["query_errors"][name] = error

    # The host-side OA-1 inventory supplies the actual data path from the
    # running Windows service command line. It is more reliable than assuming
    # the installer's documented default and needs no privileged SQL setting.
    host_data_dir = os.environ.get("PG94_POSTGRES_DATA_DIR", "").strip()
    if host_data_dir:
        snapshot["data_directory"] = host_data_dir
        snapshot["query_sources"]["data_directory"] = "oa1_running_service_inventory"
    explicit_log_dir = os.environ.get("PG94_LOG_DIR", "").strip()
    if explicit_log_dir:
        snapshot["resolved_log_directory"] = str(Path(explicit_log_dir).expanduser().resolve())
        snapshot["log_directory_discovery"] = {"source": "operator_configuration", "exists": Path(snapshot["resolved_log_directory"]).is_dir()}
        snapshot["query_sources"]["resolved_log_directory"] = "operator_configuration"
    elif snapshot.get("log_directory") and snapshot.get("data_directory"):
        log_path = Path(str(snapshot["log_directory"]))
        if not log_path.is_absolute():
            log_path = Path(str(snapshot["data_directory"])) / log_path
        snapshot["resolved_log_directory"] = str(log_path.resolve())
        snapshot["log_directory_discovery"] = {"source": "live_read_only_sql", "exists": Path(snapshot["resolved_log_directory"]).is_dir()}
        snapshot["query_sources"]["resolved_log_directory"] = "live_read_only_sql"
    elif snapshot.get("data_directory"):
        discovery = resolve_postgresql_log_directory(snapshot["data_directory"])
        if discovery:
            snapshot["resolved_log_directory"] = discovery["path"]
            snapshot["log_directory_discovery"] = discovery
            snapshot["query_sources"]["resolved_log_directory"] = "host_postgresql_config_read_only"

    snapshot["capacity_snapshot_complete"] = all(
        snapshot.get(key) is not None
        for key in ("max_connections", "superuser_reserved_connections", "reserved_connections", "current_cluster_sessions")
    )
    snapshot["monitoring_restricted_fields"] = sorted(snapshot["query_errors"].keys())
    return snapshot


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def safe_urlopen(request: urllib.request.Request, timeout: float):
    """Open an explicitly selected endpoint without following redirects."""
    opener = urllib.request.build_opener(_NoRedirectHandler())
    return opener.open(request, timeout=timeout)


def check_app_health() -> dict[str, Any]:
    url = os.environ.get("PG94_APP_HEALTH_URL", "http://127.0.0.1:8484/healthz").strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in LOCAL_HOSTS or parsed.username or parsed.password or parsed.fragment or parsed.query:
        return outcome("Application health endpoint", "BLOCKED", "Health URL must be a credential-free HTTP(S) loopback URL without query parameters or fragments; remote endpoints and redirect targets are not probed.", url_host=parsed.hostname)
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "XACIONA-PG94-Acceptance/1"}, method="GET")
    try:
        with safe_urlopen(request, timeout=5) as response:
            status = int(response.status)
            body = response.read(8192).decode("utf-8", "replace")
        if status < 200 or status >= 300:
            return outcome("Application health endpoint", "FAIL", f"HTTP health endpoint returned {status}.", http_status=status)
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            payload = {}
        if payload.get("status") != "ok":
            return outcome("Application health endpoint", "REVIEW_REQUIRED", "Endpoint responded successfully but did not return the expected {status: ok} health payload.", http_status=status)
        return outcome("Application health endpoint", "PASS", "Loopback application liveness endpoint returned status=ok.", http_status=status)
    except urllib.error.HTTPError as exc:
        return outcome("Application health endpoint", "FAIL", f"Loopback application health endpoint returned HTTP {exc.code}; redirects are not followed.", http_status=exc.code, url_host=parsed.hostname)
    except Exception as exc:
        error = safe_error(exc)
        return outcome("Application health endpoint", "BLOCKED", f"Loopback application health endpoint could not be verified ({error['type']}).", url_host=parsed.hostname, error=error)


def send_alert_and_require_ack(alerts: list[dict[str, Any]] | None = None, *, severity: str = "warning") -> dict[str, Any]:
    url = os.environ.get("PG94_ALERT_WEBHOOK_URL", "").strip()
    if not url:
        return outcome("Synthetic alert delivery and acknowledgement", "BLOCKED", "PG94_ALERT_WEBHOOK_URL is not configured; no alert was sent.")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in LOCAL_HOSTS):
        return outcome("Synthetic alert delivery and acknowledgement", "BLOCKED", "Alert endpoint must use HTTPS or loopback HTTP.")
    if parsed.username or parsed.password or parsed.fragment:
        return outcome("Synthetic alert delivery and acknowledgement", "BLOCKED", "Alert endpoint URLs must not embed credentials or fragments; use PG94_ALERT_WEBHOOK_TOKEN for bearer authentication.")
    approved_hash = os.environ.get("PG94_TEST_RECEIVER_APPROVAL_SHA256", "").strip()
    approval_reference = os.environ.get("PG94_TEST_RECEIVER_APPROVAL_REFERENCE", "").strip()
    if (not approval_reference or not approved_hash
            or approved_hash != hashlib.sha256(url.encode("utf-8")).hexdigest()):
        return outcome("Synthetic alert delivery and acknowledgement", "BLOCKED",
                       "An owner-approved test receiver binding is required; no alert was sent.")
    if severity not in {"warning", "critical"}:
        return outcome("Synthetic alert delivery and acknowledgement", "BLOCKED", "Unsupported test severity.")
    event_id = "pg94-test-" + uuid.uuid4().hex
    has_live_alerts = bool(alerts)
    event_alerts = alerts or [{"code": "PG94_SYNTHETIC_" + severity.upper() + "_TEST", "severity": severity,
                              "simulation": True, "message": "Synthetic alert delivery test."}]
    payload = {
        "event_id": event_id,
        "event_type": "xaciona.pg94.monitoring.threshold" if has_live_alerts else "xaciona.pg94.alert_pipeline_test",
        "severity": severity,
        "message": "XACIONA monitoring threshold was reached." if has_live_alerts else "Synthetic warning event for XACIONA alert pipeline acceptance; this is not a production incident.",
        "generated_at_utc": utc_now(),
        "synthetic": not has_live_alerts,
        "alerts": event_alerts,
    }
    headers = {"Content-Type": "application/json", "Accept": "application/json", "Idempotency-Key": event_id, "User-Agent": "XACIONA-PG94-Acceptance/1"}
    token = os.environ.get("PG94_ALERT_WEBHOOK_TOKEN", "")
    if token:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    try:
        with safe_urlopen(request, timeout=10) as response:
            status = int(response.status)
            response_body = response.read(8192).decode("utf-8", "replace")
            ack_header = (response.headers.get("X-Xaciona-Acknowledged", "").lower() == "true"
                          and response.headers.get("X-Xaciona-Event-Id") == event_id)
        try:
            ack_payload = json.loads(response_body)
        except json.JSONDecodeError:
            ack_payload = {}
        ack = ack_header or (isinstance(ack_payload, dict) and ack_payload.get("acknowledged") is True
                             and ack_payload.get("event_id") == event_id)
        if 200 <= status < 300 and ack:
            return outcome("Synthetic alert delivery and acknowledgement", "PASS", "Webhook accepted the synthetic event and returned an explicit acknowledgement.", event_id=event_id, http_status=status, acknowledged=True)
        return outcome("Synthetic alert delivery and acknowledgement", "FAIL", "Webhook responded but did not provide the required explicit acknowledgement.", event_id=event_id, http_status=status, acknowledged=False)
    except urllib.error.HTTPError as exc:
        return outcome("Synthetic alert delivery and acknowledgement", "FAIL", f"Webhook rejected the synthetic event or attempted an HTTP redirect (HTTP {exc.code}).", event_id=event_id, http_status=exc.code, acknowledged=False)
    except Exception as exc:
        return outcome("Synthetic alert delivery and acknowledgement", "BLOCKED", f"Webhook delivery could not be verified ({type(exc).__name__}).", event_id=event_id, acknowledged=False)


def run_oa2() -> dict[str, Any]:
    checks: list[dict[str, Any]] = [check_app_health()]
    snap: dict[str, Any] | None = None
    try:
        with connect_db() as conn:
            row = conn.execute("SELECT 1, current_setting('transaction_read_only')").fetchone()
            if row and row[0] == 1 and str(row[1]).lower() in {"on", "true", "1"}:
                snap = db_snapshot(conn)
                if snap.get("user") == "xaciona_app":
                    checks.append(outcome(
                        "PostgreSQL application-role health", "PASS",
                        "xaciona_app completed SELECT 1 in a read-only session.",
                        database=snap.get("database"), server_version=snap.get("server_version"),
                    ))
                else:
                    checks.append(outcome(
                        "PostgreSQL application-role health", "FAIL",
                        "Connected database identity did not match xaciona_app.",
                        user=snap.get("user"),
                    ))
                required_monitor_fields = (
                    "max_connections", "current_cluster_sessions", "current_database_sessions",
                )
                missing_monitor_fields = [name for name in required_monitor_fields if snap.get(name) is None]
                monitor_status = "PASS" if not missing_monitor_fields else "REVIEW_REQUIRED"
                checks.append(outcome(
                    "Database monitoring snapshot", monitor_status,
                    "Privilege-aware read-only monitoring snapshot collected." if not missing_monitor_fields else
                    "Application-role health passed, but one or more optional monitoring values are not visible to xaciona_app. Do not grant pg_monitor to xaciona_app merely to satisfy this check; use the approved monitoring identity or record the unavailable fields.",
                    current_database_sessions=snap.get("current_database_sessions"),
                    current_cluster_sessions=snap.get("current_cluster_sessions"),
                    max_connections=snap.get("max_connections"),
                    missing_fields=missing_monitor_fields,
                    restricted_fields=snap.get("monitoring_restricted_fields", []),
                ))
            else:
                snap = db_snapshot(conn)
                checks.append(outcome(
                    "PostgreSQL application-role health", "FAIL",
                    "The application-role probe did not confirm SELECT 1 in a read-only transaction.",
                    user=snap.get("user"), read_only=(row[1] if row else None),
                ))
                checks.append(outcome("Database monitoring snapshot", "REVIEW_REQUIRED", "A partial PostgreSQL snapshot was collected."))
    except Exception as exc:
        snap = None
        checks.append(outcome("PostgreSQL application-role health", "BLOCKED", f"Staging database health could not be verified ({type(exc).__name__}).", error=safe_error(exc)))
        checks.append(outcome("Database monitoring snapshot", "BLOCKED", "PostgreSQL monitoring could not be queried because the application-role connection preflight failed."))

    alerts: list[dict[str, Any]] = []
    try:
        app_data = Path(os.environ.get("PG94_APP_DATA_DIR") or os.environ.get("XACIONACHAT_DATA") or os.environ.get("XACIONA_DATA") or os.environ.get("OFFICECHAT_DATA") or (Path.cwd() / "data")).expanduser().resolve()
        pg_data_raw = os.environ.get("PG94_POSTGRES_DATA_DIR", "").strip() or (str(snap.get("data_directory", "")) if snap else "")
        data_paths = [("application_data", app_data)]
        if pg_data_raw:
            pg_data = Path(pg_data_raw).expanduser().resolve()
            if pg_data != app_data:
                data_paths.append(("postgresql_data", pg_data))
        warning_pct = env_float("PG94_DISK_FREE_WARNING_PERCENT", 20.0, 1.0, 90.0)
        disk_evidence = []
        missing_volumes = []
        for label, path in data_paths:
            if not path.exists():
                missing_volumes.append(label)
                continue
            usage = shutil.disk_usage(path)
            free_percent = usage.free / usage.total * 100 if usage.total else 0.0
            disk_evidence.append({"volume": label, "path": str(path), "total_bytes": usage.total, "free_bytes": usage.free, "free_percent": round(free_percent, 2)})
            if is_low_disk(free_percent, warning_pct):
                alerts.append({"code": "DISK_FREE_LOW", "severity": "warning", "volume": label, "free_percent": round(free_percent, 2), "threshold_percent": warning_pct})

        connection_metrics_available = bool(snap) and all(
            snap.get(key) is not None for key in ("max_connections", "superuser_reserved_connections", "reserved_connections", "current_cluster_sessions")
        )
        if connection_metrics_available:
            reserved = int(snap["superuser_reserved_connections"]) + int(snap["reserved_connections"])
            usable = max(1, int(snap["max_connections"]) - reserved)
            active_pct = int(snap["current_cluster_sessions"]) / usable * 100
            connection_warning = env_float("PG94_CONNECTION_WARNING_PERCENT", 80.0, 1.0, 99.0)
            if active_pct >= connection_warning:
                alerts.append({"code": "DB_CONNECTIONS_HIGH", "severity": "warning", "active_percent": round(active_pct, 2), "threshold_percent": connection_warning})
        volume_status = "PASS" if disk_evidence and not missing_volumes else "BLOCKED"
        if not connection_metrics_available and volume_status == "PASS":
            threshold_status = "REVIEW_REQUIRED"
            threshold_detail = "Disk thresholds were evaluated; database connection thresholds remain unverified because xaciona_app cannot see the required monitoring values."
        elif volume_status != "PASS":
            threshold_status = "BLOCKED"
            threshold_detail = "One or more configured application/PostgreSQL storage paths could not be inspected."
        else:
            threshold_status = "PASS"
            threshold_detail = "Application/PostgreSQL disk and database connection thresholds were evaluated without load or configuration changes."
        checks.append(outcome(
            "Host and database threshold evaluation", threshold_status, threshold_detail,
            alerts_generated=len(alerts), alerts=alerts, disk_volumes=disk_evidence,
            missing_volumes=missing_volumes, connection_metrics_available=connection_metrics_available,
            warning_free_percent=warning_pct,
        ))
    except Exception as exc:
        checks.append(outcome("Host and database threshold evaluation", "BLOCKED", f"Monitoring thresholds could not be fully evaluated ({type(exc).__name__}).", error=safe_error(exc)))
    deliveries = {level: send_alert_and_require_ack(severity=level) for level in ("warning", "critical")}
    delivery_status = "PASS" if all(d["status"] == "PASS" for d in deliveries.values()) else (
        "FAIL" if any(d["status"] == "FAIL" for d in deliveries.values()) else "BLOCKED")
    checks.append(outcome("Synthetic alert delivery and acknowledgement", delivery_status,
                          "Warning and critical test deliveries require event-bound acknowledgements.",
                          deliveries=deliveries))
    return {
        "schema_version": SCHEMA_VERSION, "stage": "OA2", "generated_utc": utc_now(),
        "overall_status": overall_status(checks), "checks": checks, "database_snapshot": snap,
        "target": evidence_target(),
        "generated_alerts": alerts,
        "safety": {"sql_read_only": True, "database_writes": False, "service_changes": False, "synthetic_notification_only_when_no_threshold_triggered": True},
    }


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def file_inventory(directory: str, patterns: tuple[str, ...], retention_days: int) -> dict[str, Any]:
    path = Path(directory).expanduser().resolve()
    if not path.is_dir():
        return {"status": "BLOCKED", "path": str(path), "count": 0, "detail": "Configured directory is missing or inaccessible."}
    files: list[Path] = []
    for pattern in patterns:
        files.extend(p for p in path.glob(pattern) if p.is_file())
    files = sorted(set(files), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        return {"status": "BLOCKED", "path": str(path), "count": 0, "detail": "No matching evidence files were found."}
    now = time.time()
    newest_days = max(0.0, (now - files[0].stat().st_mtime) / 86400)
    within = [p for p in files if now - p.stat().st_mtime <= retention_days * 86400]
    expired = [p for p in files if now - p.stat().st_mtime > retention_days * 86400]
    sample = [{"name": p.name, "size_bytes": p.stat().st_size, "modified_utc": datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat()} for p in files[:100]]
    status = "FAIL" if expired else ("PASS" if within else "FAIL")
    return {"status": status, "path": str(path), "count": len(files), "within_retention_count": len(within), "expired_count": len(expired), "expired_names": [p.name for p in expired[:25]], "retention_days": retention_days, "newest_age_days": round(newest_days, 3), "files": sample, "detail": "File inventory collected; artifacts older than the configured maximum retention window are flagged but never deleted. This does not prove a scheduled rotation policy is enforcing retention."}


def run_oa3() -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    # Match the application's precedence, including an explicitly empty primary
    # setting. A fallback alias must not turn an unset mode into a false pass.
    application_mode = str(os.environ.get("XACIONA_DB_SSL_MODE",
        os.environ.get("DATABASE_SSL_MODE", ""))).strip().lower()
    if application_mode not in {"", "disable", "allow", "prefer", "require", "verify-ca", "verify-full"}:
        application_mode = "invalid"
    checks.append(outcome(
        "Application TLS configuration", "PASS" if application_mode == "verify-full" else "BLOCKED",
        "The collector process specifies verify-full; deployed worker configuration still requires operator verification."
        if application_mode == "verify-full" else
        "The collector process does not specify verify-full for the application. Verify the deployed worker configuration.",
        configured_mode=application_mode, deployed_worker_verified=False,
    ))
    snap = None
    try:
        with connect_db() as conn:
            snap = db_snapshot(conn)
        if snap.get("ssl_in_use") is True:
            checks.append(outcome("Live PostgreSQL TLS session", "PASS", "The inspected PostgreSQL session is encrypted.", tls_version=snap.get("tls_version"), cipher=snap.get("tls_cipher")))
        elif snap.get("ssl_in_use") is False:
            checks.append(outcome("Live PostgreSQL TLS session", "FAIL", "The current PostgreSQL connection is not using TLS."))
        else:
            checks.append(outcome("Live PostgreSQL TLS session", "BLOCKED", "The current session's TLS state was not visible to the acceptance identity.", restricted_fields=snap.get("monitoring_restricted_fields", [])))
    except Exception as exc:
        error = safe_error(exc)
        checks.append(outcome("Live PostgreSQL TLS session", "BLOCKED", f"Could not inspect the live PostgreSQL TLS session ({error['type']}).", error=error))

    root_cert = os.environ.get("PG94_TLS_ROOT_CERT", "").strip()
    strict_ssl_ok = False
    try:
        with connect_db(sslmode="verify-full", timeout=5) as conn:
            tls_row = conn.execute("SELECT ssl, version FROM pg_stat_ssl WHERE pid=pg_backend_pid()").fetchone()
            strict_ssl_ok = bool(tls_row and tls_row[0])
        if strict_ssl_ok:
            checks.append(outcome("TLS certificate and hostname validation", "PASS", "A verify-full PostgreSQL connection succeeded and pg_stat_ssl confirmed TLS.", root_certificate_configured=bool(root_cert)))
        else:
            checks.append(outcome("TLS certificate and hostname validation", "FAIL", "verify-full connection did not report an encrypted session."))
    except Exception as exc:
        error = safe_error(exc)
        checks.append(outcome("TLS certificate and hostname validation", "BLOCKED", f"TLS verify-full validation could not complete ({error['type']}); inspect the recorded SQLSTATE/message and confirm that the certificate SAN matches PG94_DB_HOST and the CA is trusted.", error=error, database_host=os.environ.get("PG94_DB_HOST", "127.0.0.1"), root_certificate_configured=bool(root_cert)))

    if snap and snap.get("ssl_in_use") is not None:
        collector_enabled = str(snap.get("logging_collector", "")).lower() in {"on", "true", "1"}
        rotation_configured = str(snap.get("log_rotation_age", "0")) not in {"0", "0ms", "0min"} or str(snap.get("log_rotation_size", "0")) not in {"0", "0kB"}
        log_config_status = "PASS" if collector_enabled and rotation_configured else "REVIEW_REQUIRED"
        log_config_detail = "PostgreSQL log collector is enabled and at least one rotation limit is configured." if log_config_status == "PASS" else "PostgreSQL log collector or rotation limits are not fully configured; verify an approved external logging/rotation service if logs are managed outside PostgreSQL."
        checks.append(outcome("PostgreSQL logging and rotation configuration", log_config_status, log_config_detail, logging_collector=snap.get("logging_collector"), log_destination=snap.get("log_destination"), log_directory=snap.get("resolved_log_directory") or snap.get("log_directory"), log_filename=snap.get("log_filename"), log_rotation_age=snap.get("log_rotation_age"), log_rotation_size=snap.get("log_rotation_size"), log_truncate_on_rotation=snap.get("log_truncate_on_rotation"), restricted_fields=snap.get("monitoring_restricted_fields", [])))
    elif snap:
        checks.append(outcome("PostgreSQL logging and rotation configuration", "REVIEW_REQUIRED", "PostgreSQL connection succeeded, but logging configuration values were not visible to xaciona_app. Inspect the host-side PostgreSQL configuration or use a dedicated monitoring identity; do not grant pg_monitor to xaciona_app.", restricted_fields=snap.get("monitoring_restricted_fields", [])))
    else:
        checks.append(outcome("PostgreSQL logging and rotation configuration", "BLOCKED", "No live PostgreSQL configuration snapshot is available."))

    backup_dir = os.environ.get("PG94_BACKUP_DIR", "").strip()
    retention_days = env_int("PG94_BACKUP_RETENTION_DAYS", 30, 1, 3650)
    if backup_dir:
        inventory = file_inventory(backup_dir, ("*.dump", "*.backup", "*.bak", "*.sql"), retention_days)
        checks.append(outcome("Backup artifact and retention inventory", inventory["status"], inventory["detail"], **{k: v for k, v in inventory.items() if k not in {"status", "detail"}}))
    else:
        inventory = None
        checks.append(outcome("Backup artifact and retention inventory", "BLOCKED", "PG94_BACKUP_DIR is not configured; no backup directory was inspected."))

    log_dir = os.environ.get("PG94_LOG_DIR", "").strip()
    if not log_dir and snap and snap.get("resolved_log_directory"):
        candidate_log = Path(str(snap["resolved_log_directory"]))
        if candidate_log.is_dir():
            log_dir = str(candidate_log)
    elif not log_dir and snap and snap.get("log_directory"):
        candidate_log = Path(str(snap["log_directory"]))
        if not candidate_log.is_absolute() and snap.get("data_directory"):
            candidate_log = Path(str(snap["data_directory"])) / candidate_log
        if candidate_log.is_dir():
            log_dir = str(candidate_log)
    log_retention = env_int("PG94_LOG_RETENTION_DAYS", 30, 1, 3650)
    if log_dir:
        logs = file_inventory(log_dir, ("*.log", "*.csv", "*.jsonl"), log_retention)
        checks.append(outcome("PostgreSQL log retention inventory", logs["status"], logs["detail"], **{k: v for k, v in logs.items() if k not in {"status", "detail"}}))
    else:
        logs = None
        checks.append(outcome("PostgreSQL log retention inventory", "BLOCKED", "PG94_LOG_DIR is not configured; no log rotation/retention directory was inspected."))

    task_name = os.environ.get("PG94_RETENTION_TASK_NAME", "").strip()
    retention_task_ok = False
    if task_name and os.name == "nt":
        try:
            result = subprocess.run(["schtasks.exe", "/Query", "/TN", task_name, "/FO", "CSV", "/V"], capture_output=True, text=True, timeout=15, check=False)
            task_rows = list(__import__("csv").DictReader(result.stdout.splitlines())) if result.returncode == 0 else []
            task_row = task_rows[0] if task_rows else {}
            lowered = {str(k).lower(): str(v).strip() for k, v in task_row.items()}
            status_text = next((v for k, v in lowered.items() if k.endswith("status")), "")
            action_text = " ".join(v for k, v in lowered.items() if "task to run" in k or "action" in k)
            last_result = next((v for k, v in lowered.items() if "last result" in k), "")
            next_run = next((v for k, v in lowered.items() if "next run" in k), "")
            task_enabled = bool(task_row) and status_text.lower() not in {"disabled", "", "unknown"}
            action_mentions_retention = "retention" in action_text.lower() or "backup" in action_text.lower()
            last_run_successful = last_result in {"0", "0x0", "The operation completed successfully. (0x0)"}
            next_run_scheduled = bool(next_run) and next_run.lower() not in {"n/a", "none", ""}
            retention_task_ok = task_enabled and action_mentions_retention and last_run_successful and next_run_scheduled
            task_status = "PASS" if retention_task_ok else ("REVIEW_REQUIRED" if task_row else "FAIL")
            checks.append(outcome("Retention scheduler registration", task_status, "Scheduled Task was queried read-only; acceptance requires enabled status, retention/backup action classification, successful last result and a next scheduled run. The action command itself is not copied into evidence.", task_name=task_name, registered=bool(task_row), enabled=task_enabled, action_mentions_retention=action_mentions_retention, last_run_successful=last_run_successful, next_run_scheduled=next_run_scheduled))
        except Exception as exc:
            checks.append(outcome("Retention scheduler registration", "BLOCKED", f"Could not query the configured retention task ({type(exc).__name__})."))
    else:
        checks.append(outcome("Retention scheduler registration", "BLOCKED", "PG94_RETENTION_TASK_NAME is not configured or this is not Windows; automated retention scheduling is unverified."))

    policy_path = os.environ.get("PG94_RETENTION_POLICY_FILE", "").strip()
    if policy_path and Path(policy_path).is_file():
        try:
            policy = json.loads(Path(policy_path).read_text(encoding="utf-8"))
            required = {"backup_retention_days", "log_retention_days", "owner", "enforcement", "approved_by", "approved_utc"}
            missing = sorted(required - set(policy))
            if missing:
                checks.append(outcome("Declared retention policy", "FAIL", "Retention policy file is missing required fields.", missing_fields=missing))
            elif int(policy["backup_retention_days"]) != retention_days or int(policy["log_retention_days"]) != log_retention or not all(isinstance(policy[key], str) and policy[key].strip() for key in ("owner", "enforcement", "approved_by", "approved_utc")):
                checks.append(outcome("Declared retention policy", "FAIL", "Declared retention days must match inventory thresholds and owner, enforcement and operator approval must be recorded."))
            else:
                approved_at = datetime.fromisoformat(policy["approved_utc"].replace("Z", "+00:00"))
                if approved_at.tzinfo is None or approved_at > datetime.now(timezone.utc):
                    raise ValueError("Retention approval must have a timezone and cannot be in the future.")
                policy_status = "PASS" if retention_task_ok else "REVIEW_REQUIRED"
                policy_evidence = {
                    "backup_retention_days": int(policy["backup_retention_days"]),
                    "log_retention_days": int(policy["log_retention_days"]),
                    "owner_present": bool(str(policy["owner"]).strip()),
                    "enforcement_reference_present": bool(str(policy["enforcement"]).strip()),
                    "approval_record_present": True,
                }
                checks.append(outcome("Declared retention policy", policy_status, "Retention policy is declared; automated enforcement is accepted only when the configured Windows Scheduled Task is present, enabled and its action is recognizably retention-related." if retention_task_ok else "Retention policy is declared, but a verified enabled retention task is still required.", policy=policy_evidence))
        except Exception as exc:
            checks.append(outcome("Declared retention policy", "FAIL", f"Retention policy file could not be parsed ({type(exc).__name__})."))
    else:
        checks.append(outcome("Declared retention policy", "BLOCKED", "PG94_RETENTION_POLICY_FILE is not configured or does not exist."))

    return {
        "schema_version": SCHEMA_VERSION, "stage": "OA3", "generated_utc": utc_now(),
        "overall_status": overall_status(checks), "checks": checks, "database_snapshot": snap,
        "target": evidence_target(),
        "backup_inventory": inventory, "log_inventory": logs,
        "safety": {"sql_read_only": True, "file_deletion": False, "retention_jobs_created_or_changed": False, "certificate_store_changed": False},
    }


def pool_load_test(
    concurrency: int,
    requests: int,
    query_seconds: float,
    *,
    pool_min_size: int,
    pool_max_size: int,
    pool_timeout: float,
    max_waiting: int,
    connect_timeout: int,
    reconnect_timeout: float,
    close_timeout: float,
    max_lifetime: float,
    max_idle: float,
) -> dict[str, Any]:
    host, port, database, user, password = validate_target()
    try:
        from psycopg_pool import ConnectionPool  # type: ignore
    except ImportError as exc:
        raise RuntimeError("psycopg_pool is unavailable; cannot exercise XACIONA's configured pool contract.") from exc

    kwargs: dict[str, Any] = {
        "host": host,
        "port": port,
        "dbname": database,
        "user": user,
        "password": password,
        "connect_timeout": connect_timeout,
        "application_name": "XACIONA-PG94-Pool-Acceptance",
        "sslmode": configured_sslmode(),
        "autocommit": True,
    }
    if kwargs["sslmode"] == "verify-full":
        kwargs["gssencmode"] = "disable"
    root_cert = os.environ.get("PG94_TLS_ROOT_CERT", "").strip()
    if root_cert:
        kwargs["sslrootcert"] = str(Path(root_cert).expanduser().resolve())
    pool = ConnectionPool(
        conninfo="",
        kwargs=kwargs,
        min_size=pool_min_size,
        max_size=pool_max_size,
        timeout=pool_timeout,
        max_waiting=max_waiting,
        reconnect_timeout=reconnect_timeout,
        max_lifetime=max_lifetime,
        max_idle=max_idle,
        open=False,
    )
    latencies: list[float] = []
    failures: list[str] = []
    started_all = time.perf_counter()
    try:
        pool.open(wait=True, timeout=max(5.0, pool_timeout))

        def task(_: int) -> float:
            started = time.perf_counter()
            with pool.connection(timeout=pool_timeout) as conn:
                conn.execute("SET default_transaction_read_only = on")
                conn.execute("SELECT pg_sleep(%s), 1", (query_seconds,)).fetchone()
            return (time.perf_counter() - started) * 1000.0

        with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as executor:
            futures = [executor.submit(task, i) for i in range(requests)]
            for future in concurrent.futures.as_completed(futures):
                try:
                    latencies.append(future.result())
                except Exception as exc:
                    failures.append(type(exc).__name__)
        elapsed = time.perf_counter() - started_all
        stats = pool.get_stats() if callable(getattr(pool, "get_stats", None)) else {}
    finally:
        pool.close(timeout=close_timeout)
    ordered = sorted(latencies)
    p95_index = max(0, min(len(ordered) - 1, int(__import__("math").ceil(0.95 * len(ordered)) - 1))) if ordered else 0
    safe_stats = {str(k): v for k, v in stats.items() if k in {"pool_size", "pool_available", "requests_waiting", "requests_num", "requests_errors", "connections_num"} and isinstance(v, (int, float)) and not isinstance(v, bool)} if isinstance(stats, dict) else {}
    return {
        "concurrency": concurrency, "requests": requests, "successes": len(latencies),
        "failures": len(failures), "failure_types": sorted(set(failures)),
        "elapsed_seconds": round(elapsed, 4), "throughput_per_second": round(len(latencies) / elapsed, 3) if elapsed else 0,
        "latency_ms_p50": round(statistics.median(latencies), 3) if latencies else None,
        "latency_ms_p95": round(ordered[p95_index], 3) if ordered else None,
        "latency_ms_max": round(max(latencies), 3) if latencies else None,
        "pool_min_size": pool_min_size, "pool_max_size": pool_max_size,
        "pool_max_waiting": max_waiting, "pool_timeout_seconds": pool_timeout,
        "connect_timeout_seconds": connect_timeout, "reconnect_timeout_seconds": reconnect_timeout,
        "close_timeout_seconds": close_timeout, "max_connection_lifetime_seconds": max_lifetime,
        "max_idle_seconds": max_idle,
        "pool_stats": safe_stats,
        "query": "SELECT pg_sleep(parameter), 1", "writes": False,
    }


def run_oa4() -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    try:
        with connect_db() as conn:
            snap = db_snapshot(conn)
        pool_config = app_pool_config()
        pool_min = int(pool_config["pool_min"])
        pool_max = int(pool_config["pool_max"])
        processes = env_int("PG94_APP_PROCESS_COUNT", 1, 1, 256)
        other_reserve = env_int("PG94_NON_APP_CONNECTION_RESERVE", 10, 0, 10000)
        capacity_fields = ("max_connections", "superuser_reserved_connections", "reserved_connections", "current_cluster_sessions")
        missing_capacity_fields = [key for key in capacity_fields if snap.get(key) is None]
        if missing_capacity_fields:
            checks.append(outcome("PostgreSQL connection capacity", "BLOCKED", "The xaciona_app role cannot read all server-wide connection capacity values. Do not grant pg_monitor to the application role; supply a dedicated least-privilege monitoring identity or reviewed server configuration evidence.", missing_fields=missing_capacity_fields, restricted_fields=snap.get("monitoring_restricted_fields", [])))
            checks.append(outcome("Controlled read-only connection load", "BLOCKED", "Load test was withheld because current server-wide connection headroom could not be proven safely."))
            return {
                "schema_version": SCHEMA_VERSION, "stage": "OA4", "generated_utc": utc_now(),
                "overall_status": overall_status(checks), "checks": checks, "database_snapshot": snap, "load_test": None,
                "safety": {"database_target_restricted_to_loopback_staging": True, "sql_read_only": True, "writes": False, "maximum_concurrency": 16},
            }
        capacity = int(snap["max_connections"]) - int(snap["superuser_reserved_connections"]) - int(snap["reserved_connections"])
        app_budget = pool_max * processes
        total_budget = app_budget + other_reserve
        current_sessions = int(snap["current_cluster_sessions"])
        available_now = max(0, capacity - current_sessions)
        if pool_min > pool_max:
            checks.append(outcome("Application pool bounds", "FAIL", "Configured pool minimum exceeds maximum.", pool_min=pool_min, pool_max=pool_max))
        else:
            checks.append(outcome("Application pool bounds", "PASS", "Pool minimum/maximum values are valid.", pool_min=pool_min, pool_max=pool_max))
        budget_status = "PASS" if total_budget <= capacity else "FAIL"
        checks.append(outcome("PostgreSQL connection budget", budget_status, "Worst-case app pool budget plus reserved operational connections compared with PostgreSQL limits.", max_connections=snap["max_connections"], reserved_connections=snap["superuser_reserved_connections"] + snap["reserved_connections"], effective_capacity=capacity, app_pool_budget=app_budget, other_reserve=other_reserve, total_budget=total_budget, current_cluster_sessions=current_sessions, available_connections_now=available_now, current_database_sessions=snap["current_database_sessions"]))
        concurrency = env_int("PG94_LOAD_CONCURRENCY", 4, 1, 16)
        requests = env_int("PG94_LOAD_REQUESTS", 16, 1, 256)
        query_seconds = env_float("PG94_LOAD_QUERY_SECONDS", 0.05, 0.001, 0.25)
        pool_timeout = float(pool_config["pool_timeout"])
        max_waiting = int(pool_config["max_waiting"])
        latency_limit = env_float("PG94_LOAD_P95_LIMIT_MS", 1500.0, 50.0, 30000.0)
        safe_headroom = max(0, available_now - other_reserve)
        if pool_min > 16 or pool_min > safe_headroom:
            checks.append(outcome("Controlled read-only connection load", "BLOCKED", "Configured pool minimum would exceed the acceptance runner's 16-connection safety cap or the live headroom after preserving the non-application reserve; reduce XACIONA_DB_POOL_MIN before testing.", configured_pool_min=pool_min, safety_cap=16, safe_headroom=safe_headroom))
            load = None
        elif safe_headroom < 1 or concurrency > min(16, safe_headroom):
            checks.append(outcome("Controlled read-only connection load", "BLOCKED", "Requested concurrency exceeds the calculated staging-safe live connection headroom after preserving the non-application reserve; reduce PG94_LOAD_CONCURRENCY or increase approved capacity.", requested_concurrency=concurrency, capacity=capacity, current_cluster_sessions=current_sessions, available_connections_now=available_now, safe_headroom=safe_headroom, other_reserve=other_reserve))
            load = None
        else:
            load = pool_load_test(
                concurrency, requests, query_seconds,
                pool_min_size=pool_min,
                pool_max_size=pool_max,
                pool_timeout=pool_timeout,
                max_waiting=max_waiting,
                connect_timeout=int(pool_config["connect_timeout"]),
                reconnect_timeout=float(pool_config["reconnect_timeout"]),
                close_timeout=float(pool_config["close_timeout"]),
                max_lifetime=float(pool_config["max_lifetime"]),
                max_idle=float(pool_config["max_idle"]),
            )
            load_status = "PASS" if load["failures"] == 0 and load["latency_ms_p95"] is not None and load["latency_ms_p95"] <= latency_limit else "FAIL"
            checks.append(outcome("Controlled read-only connection load", load_status, "Bounded concurrent SELECT/pg_sleep load completed; no DML or schema operations were issued.", **load, p95_limit_ms=latency_limit))
    except Exception as exc:
        snap = None
        load = None
        checks.append(outcome("PostgreSQL connection capacity", "BLOCKED", f"Could not inspect live PostgreSQL connection capacity ({type(exc).__name__})."))
        checks.append(outcome("Controlled read-only connection load", "BLOCKED", "Load test did not run because the staging connection preflight did not pass."))
    return {
        "schema_version": SCHEMA_VERSION, "stage": "OA4", "generated_utc": utc_now(),
        "overall_status": overall_status(checks), "checks": checks, "database_snapshot": snap, "load_test": load,
        "target": evidence_target(),
        "safety": {"database_target_restricted_to_loopback_staging": True, "sql_read_only": True, "writes": False, "maximum_concurrency": 16},
    }


def read_latest_stage(stage: str) -> dict[str, Any] | None:
    directory = report_root() / stage
    if not directory.is_dir():
        return None
    candidates = sorted(directory.glob(f"PG94-{stage}-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not candidates:
        return None
    try:
        return json.loads(candidates[0].read_text(encoding="utf-8"))
    except Exception:
        return None


def drill_status(name: str, status: str, detail: str, evidence: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"drill": name, "status": status, "detail": detail, "evidence": evidence or {}}


def _aware_time(value):
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.astimezone(timezone.utc) if stamp.tzinfo and stamp.utcoffset() is not None else None
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


def _drill_attested(drill, generated):
    completed = _aware_time(drill.get("completed_at_utc"))
    cutoff = _aware_time(generated)
    return (drill.get("non_destructive") is True and completed is not None
            and cutoff is not None and completed <= cutoff
            and all(isinstance(drill.get(k), str) and drill[k].strip()
                    for k in ("facilitator", "evidence_ref")))


def probe_closed_peer_connection(timeout: float = 2.0, max_attempts: int = 1) -> dict[str, Any]:
    """Create a local stream pair, close one peer, and verify EOF on the other.

    This deliberately avoids probing an assumed-unused TCP port. Windows can
    return different socket errors for port zero and ephemeral-port races make
    a bind-close-connect probe inherently nondeterministic.

    ``socket.socketpair`` is supported on Windows by Python (since Python
    3.5). Closing one stream peer makes ``recv`` on the other return ``b""``;
    this is the documented stream-connection-disconnected signal. The drill
    then separately proves application recovery with a fresh read-only
    PostgreSQL ``SELECT 1``. No configured service port is contacted by this
    synthetic failure probe.
    """
    timeout = float(timeout)
    if not 0.1 <= timeout <= 10.0:
        raise ValueError("Peer-disconnect probe timeout must be between 0.1 and 10 seconds.")
    if not isinstance(max_attempts, int) or not 1 <= max_attempts <= 10:
        raise ValueError("Peer-disconnect probe max_attempts must be between 1 and 10.")

    last_result: dict[str, Any] = {
        "observed": False,
        "signal": None,
        "port": None,
        "socket_error": None,
        "winerror": None,
        "errno": None,
        "error_type": "ProbeNotExecuted",
        "method": "socketpair_peer_close_eof",
        "attempt": 0,
        "max_attempts": max_attempts,
    }

    for attempt in range(1, max_attempts + 1):
        reader = None
        peer = None
        try:
            reader, peer = socket.socketpair()
            reader.settimeout(timeout)
            peer.close()
            peer = None

            received = reader.recv(1)
            if received == b"":
                return {
                    "observed": True,
                    "signal": "peer_closed_eof",
                    "port": None,
                    "socket_error": None,
                    "winerror": None,
                    "errno": None,
                    "error_type": "PeerClosedEOF",
                    "method": "socketpair_peer_close_eof",
                    "attempt": attempt,
                    "max_attempts": max_attempts,
                }

            last_result = {
                "observed": False,
                "signal": "unexpected_data",
                "port": None,
                "socket_error": None,
                "winerror": None,
                "errno": None,
                "error_type": "UnexpectedPeerData",
                "method": "socketpair_peer_close_eof",
                "attempt": attempt,
                "max_attempts": max_attempts,
                "diagnostic": "The closed peer unexpectedly produced data instead of EOF.",
            }
        except OSError as exc:
            winerror = getattr(exc, "winerror", None)
            os_error = getattr(exc, "errno", None)
            code = winerror if isinstance(winerror, int) else os_error
            last_result = {
                "observed": False,
                "signal": None,
                "port": None,
                "socket_error": code,
                "winerror": winerror,
                "errno": os_error,
                "error_type": type(exc).__name__,
                "method": "socketpair_peer_close_eof",
                "attempt": attempt,
                "max_attempts": max_attempts,
                "diagnostic": "The local stream-pair disconnect probe did not complete.",
            }
        finally:
            if peer is not None:
                try:
                    peer.close()
                except OSError:
                    pass
            if reader is not None:
                try:
                    reader.close()
                except OSError:
                    pass

        if last_result.get("observed"):
            return last_result

    return last_result


def run_oa5() -> dict[str, Any]:
    inputs: dict[str, str] = {}
    reports: dict[str, dict[str, Any]] = {}
    for stage in ("OA2", "OA3", "OA4"):
        files = latest_files(stage)
        try:
            raw = files[0].read_bytes() if files else b""
            reports[stage] = json.loads(raw) if raw else {}
            if raw:
                inputs[stage] = hashlib.sha256(raw).hexdigest()
        except (OSError, ValueError):
            reports[stage] = {}
    oa2, oa3, oa4 = (reports[stage] for stage in ("OA2", "OA3", "OA4"))
    checks2 = {x.get("name"): x for x in oa2.get("checks", [])}
    checks3 = {x.get("name"): x for x in oa3.get("checks", [])}
    checks4 = {x.get("name"): x for x in oa4.get("checks", [])}
    drills: list[dict[str, Any]] = []

    db_health = checks2.get("PostgreSQL application-role health", {})
    drills.append(drill_status("DR-01 PostgreSQL liveness and identity", db_health.get("status", "NOT_RUN"), db_health.get("detail", "OA-2 database health evidence is missing.")))

    # Verify deterministic stream-disconnect detection without depending on
    # an unused TCP port, Winsock error mapping, or a bind/close/connect race.
    dr02_probe = probe_closed_peer_connection(timeout=0.5, max_attempts=1)
    drills.append(drill_status(
        "DR-02 Endpoint outage detection (controlled peer closure)",
        "PASS" if dr02_probe["observed"] else "FAIL",
        "A locally controlled stream peer closure was detected as EOF; no external service or configured PostgreSQL port was contacted." if dr02_probe["observed"] else "The local stream peer-closure probe did not produce EOF.",
        {"peer_disconnect_observed": dr02_probe["observed"], "probe_signal": dr02_probe.get("signal"), "method": dr02_probe["method"], "error_type": dr02_probe["error_type"]},
    ))

    capacity_check = checks4.get("Controlled read-only connection load", {})
    drills.append(drill_status("DR-03 Bounded connection concurrency", capacity_check.get("status", "NOT_RUN"), capacity_check.get("detail", "OA-4 load evidence is missing."), capacity_check.get("evidence", {})))

    alert_check = checks2.get("Synthetic alert delivery and acknowledgement", {})
    drills.append(drill_status("DR-04 Alert delivery and acknowledgement", alert_check.get("status", "NOT_RUN"), alert_check.get("detail", "OA-2 alert delivery evidence is missing."), alert_check.get("evidence", {})))

    tls_check = checks3.get("TLS certificate and hostname validation", {})
    drills.append(drill_status("DR-05 TLS trust and hostname verification", tls_check.get("status", "NOT_RUN"), tls_check.get("detail", "OA-3 TLS validation evidence is missing."), tls_check.get("evidence", {})))

    backup_check = checks3.get("Backup artifact and retention inventory", {})
    backup_dir = os.environ.get("PG94_BACKUP_DIR", "").strip()
    backup_file = None
    backup_detail = "No configured backup artifact is available for a non-destructive listing/hash drill."
    backup_status = "BLOCKED"
    if backup_dir and Path(backup_dir).is_dir():
        candidates = sorted([p for p in Path(backup_dir).glob("*") if p.is_file() and p.suffix.lower() in {".dump", ".backup", ".bak", ".sql"}], key=lambda p: p.stat().st_mtime, reverse=True)
        if candidates:
            backup_file = candidates[0]
            digest = sha256_file(backup_file)
            if backup_file.suffix.lower() in {".dump", ".backup", ".bak"}:
                pg_restore = os.environ.get("PG94_PG_RESTORE", "").strip() or shutil.which("pg_restore") or shutil.which("pg_restore.exe")
                if pg_restore:
                    result = subprocess.run([pg_restore, "--list", str(backup_file)], capture_output=True, text=True, timeout=30, check=False)
                    backup_status = "PASS" if result.returncode == 0 and result.stdout.strip() else "FAIL"
                    backup_detail = "pg_restore --list completed without restoring or modifying a database." if backup_status == "PASS" else "pg_restore could not list the selected archive."
                else:
                    backup_status = "BLOCKED"
                    backup_detail = "pg_restore executable is unavailable; artifact was hashed but archive structure was not checked."
            else:
                backup_status = "REVIEW_REQUIRED"
                backup_detail = "SQL backup was hashed and inventoried; no database restore was attempted and SQL syntax was not validated."
            backup_evidence = {"file_name": backup_file.name, "size_bytes": backup_file.stat().st_size, "sha256": digest}
        else:
            backup_evidence = {}
    else:
        backup_evidence = {}
    if backup_check.get("status") in {"FAIL", "BLOCKED"} and backup_status == "PASS":
        backup_detail += " The archive listing passed, but the broader retention inventory still has an outstanding finding."
    drills.append(drill_status("DR-06 Backup artifact integrity/readiness", backup_status, backup_detail, backup_evidence))

    try:
        app_path = Path(os.environ.get("PG94_APP_DATA_DIR") or os.environ.get("XACIONACHAT_DATA") or os.environ.get("XACIONA_DATA") or os.environ.get("OFFICECHAT_DATA") or (Path.cwd() / "data")).expanduser().resolve()
        oa2_snapshot = oa2.get("database_snapshot") or {}
        pg_path_raw = os.environ.get("PG94_POSTGRES_DATA_DIR", "").strip() or str(oa2_snapshot.get("data_directory", ""))
        paths = [("application_data", app_path)]
        if pg_path_raw:
            pg_path = Path(pg_path_raw).expanduser().resolve()
            if pg_path != app_path:
                paths.append(("postgresql_data", pg_path))
        warning_pct = env_float("PG94_DISK_FREE_WARNING_PERCENT", 20.0, 1.0, 90.0)
        boundary_ok = is_low_disk(warning_pct - 0.01, warning_pct) and is_low_disk(warning_pct, warning_pct) and not is_low_disk(warning_pct + 0.01, warning_pct)
        volumes = []
        unavailable = []
        for label, path in paths:
            if not path.exists():
                unavailable.append(label)
                continue
            usage = shutil.disk_usage(path)
            free_pct = usage.free / usage.total * 100 if usage.total else 0.0
            volumes.append({"volume": label, "path": str(path), "total_bytes": usage.total, "free_bytes": usage.free, "free_percent": round(free_pct, 2)})
        status = "PASS" if boundary_ok and volumes and not unavailable and all(v["free_percent"] > 0 for v in volumes) else ("BLOCKED" if unavailable or not volumes else "FAIL")
        drills.append(drill_status("DR-07 Disk-capacity threshold detector", status, "Threshold boundary logic and application/PostgreSQL data-volume free-space readings completed without writing files.", {"volumes": volumes, "unavailable_volumes": unavailable, "warning_below_percent": warning_pct, "synthetic_boundary_test": boundary_ok}))
    except Exception as exc:
        drills.append(drill_status("DR-07 Disk-capacity threshold detector", "BLOCKED", f"Volume capacity could not be inspected ({type(exc).__name__})."))

    # A controlled peer closure followed by a successful real staging query
    # validates connection-loss detection and fresh-connection recovery. The
    # synthetic stream pair is local to this process; it does not interrupt
    # PostgreSQL or affect any other process's sessions.
    recovery_ok = False
    recovery_error = None
    expected_failure_observed = False
    probe_result: dict[str, Any] | None = None
    try:
        validate_target()
        probe_result = probe_closed_peer_connection(timeout=2.0)
        expected_failure_observed = probe_result["observed"]
        if not expected_failure_observed:
            raise RuntimeError(
                "The controlled stream peer-closure probe did not produce EOF "
                f"(error type {probe_result['error_type']}; method {probe_result['method']})."
            )
        attempt = 0
        for attempt in range(1, 4):
            try:
                with connect_db(timeout=5) as conn:
                    recovery_ok = conn.execute("SELECT 1").fetchone()[0] == 1
                if recovery_ok:
                    break
                recovery_error = {"type": "HealthProbeError", "message": "Staging SELECT 1 returned an unexpected result."}
            except Exception as exc:
                recovery_error = safe_error(exc)
                time.sleep(0.5)
        recovery_status = "PASS" if recovery_ok else "FAIL"
        recovery_detail = "A controlled local stream peer-closure was detected as EOF, followed by a successful fresh read-only SELECT 1 against the real staging database; no service restart or backend switch was performed." if recovery_ok else "The isolated peer-closure probe succeeded, but a fresh read-only staging connection did not recover. See sanitized recovery_error evidence."
        drills.append(drill_status("DR-08 Read-only connection recovery", recovery_status, recovery_detail, {
            "retry_attempts": attempt,
            "synthetic_failure_observed": expected_failure_observed,
            "synthetic_failure_type": "peer_closed_eof",
            "synthetic_probe_signal": probe_result.get("signal"),
            "synthetic_probe_socket_error": probe_result.get("socket_error"),
            "synthetic_port": None,
            "synthetic_probe_method": probe_result["method"],
            "synthetic_probe_attempt": probe_result.get("attempt"),
            "synthetic_probe_error_type": probe_result["error_type"],
            "synthetic_probe_winerror": probe_result.get("winerror"),
            "fresh_staging_query_verified": recovery_ok,
            "recovery_error": recovery_error,
        }))
    except ImportError as exc:
        drills.append(drill_status("DR-08 Read-only connection recovery", "BLOCKED", f"Psycopg 3 is unavailable for the synthetic failure/recovery probe ({type(exc).__name__})."))
    except RuntimeError as exc:
        blocked = "Refusing" in str(exc) or "missing" in str(exc).lower() or "must be" in str(exc).lower()
        drills.append(drill_status(
            "DR-08 Read-only connection recovery",
            "BLOCKED" if blocked else "FAIL",
            "Staging target preflight was incomplete or the controlled recovery probe failed safely." if blocked else "The controlled stream peer-closure probe did not produce EOF.",
            {"diagnostic": safe_error(exc), "synthetic_failure_observed": expected_failure_observed, "synthetic_port": None, "synthetic_probe_socket_error": (probe_result.get("socket_error") if probe_result else None), "synthetic_probe_method": (probe_result.get("method") if probe_result else None), "synthetic_probe_error_type": (probe_result.get("error_type") if probe_result else None)},
        ))
    except Exception as exc:
        error = safe_error(exc)
        drills.append(drill_status("DR-08 Read-only connection recovery", "BLOCKED" if not expected_failure_observed else "FAIL", f"Staging connection recovery could not be verified ({error['type']}).", {"synthetic_failure_observed": expected_failure_observed, "synthetic_port": None, "synthetic_probe_method": (probe_result.get("method") if probe_result else None), "error": error}))

    # Operator attestations are supplied separately and bound to the exact
    # upstream reports. Probes alone cannot attest to a facilitated exercise.
    attestation_path = os.environ.get("PG94_DRILL_ATTESTATIONS_FILE", "").strip()
    if attestation_path:
        try:
            attestation = json.loads(Path(attestation_path).read_text(encoding="utf-8-sig"))
            if (evidence_target() and set(inputs) == {"OA2", "OA3", "OA4"}
                    and attestation.get("target") == evidence_target() and attestation.get("input_sha256") == inputs):
                records = attestation.get("drills", {})
                for drill in drills:
                    record = records.get(drill["drill"][:5], {})
                    for field in ("non_destructive", "facilitator", "completed_at_utc", "evidence_ref"):
                        if field in record:
                            drill[field] = record[field]
        except (OSError, ValueError, TypeError, AttributeError):
            pass  # Missing or malformed attestations leave the gate incomplete.
    statuses = [d["status"] for d in drills]
    if not all(_drill_attested(d, utc_now()) for d in drills):
        statuses.append("BLOCKED")
    status = "FAILED" if "FAIL" in statuses else ("INCOMPLETE" if any(s not in {"PASS"} for s in statuses) else "PASSED")
    return {
        "schema_version": SCHEMA_VERSION, "stage": "OA5", "generated_utc": utc_now(),
        "overall_status": status, "drills": drills, "input_sha256": inputs, "target": evidence_target(),
        "drill_provenance": drill_provenance(evidence_target(), inputs),
        "safety": {"drill_count": len(drills), "all_database_queries_read_only": True, "service_restarts": 0, "database_writes": 0, "backup_restores": 0, "disk_filling": False},
    }


def latest_files(stage: str) -> list[Path]:
    directory = report_root() / stage
    if not directory.is_dir():
        return []
    return sorted(directory.glob(f"PG94-{stage}-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)


_REQUIRED_CHECKS = {
    "OA2": {"Application health endpoint", "PostgreSQL application-role health", "Database monitoring snapshot", "Host and database threshold evaluation", "Synthetic alert delivery and acknowledgement"},
    "OA3": {"Application TLS configuration", "Live PostgreSQL TLS session", "TLS certificate and hostname validation", "PostgreSQL logging and rotation configuration", "Backup artifact and retention inventory", "PostgreSQL log retention inventory", "Retention scheduler registration", "Declared retention policy"},
    "OA4": {"Application pool bounds", "PostgreSQL connection budget", "Controlled read-only connection load"},
}


def _validate_stage_report(stage: str, data: Any) -> bool:
    """Reject incomplete or mislabelled reports even when their summary says PASSED."""
    if not isinstance(data, dict) or data.get("stage") != stage or data.get("schema_version") != SCHEMA_VERSION or data.get("overall_status") != "PASSED":
        return False
    items = data.get("drills" if stage == "OA5" else "checks")
    if not isinstance(items, list) or not items or any(not isinstance(item, dict) or item.get("status") != "PASS" for item in items):
        return False
    names = [item.get("drill" if stage == "OA5" else "name") for item in items]
    if any(not isinstance(name, str) for name in names) or len(set(names)) != len(names):
        return False
    if stage == "OA5":
        inputs, target = data.get("input_sha256"), data.get("target")
        if (not isinstance(inputs, dict) or set(inputs) != {"OA2", "OA3", "OA4"}
                or not all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v) for v in inputs.values())
                or not isinstance(target, dict) or not target
                or data.get("drill_provenance") != drill_provenance(target, inputs)):
            return False
        recovery = next((x for x in items if x["drill"].startswith("DR-08 ")), {})
        return (len(names) == 8 and all(_drill_attested(item, data.get("generated_utc")) for item in items)
                and all(sum(name.startswith(f"DR-{n:02d} ") for name in names) == 1 for n in range(1, 9))
                and isinstance(recovery.get("evidence"), dict)
                and recovery["evidence"].get("synthetic_failure_observed") is True
                and recovery["evidence"].get("fresh_staging_query_verified") is True)
    if stage == "OA2":
        alert = next((x for x in items if x.get("name") == "Synthetic alert delivery and acknowledgement"), {})
        evidence = alert.get("evidence")
        deliveries = evidence.get("deliveries", {}) if isinstance(evidence, dict) else {}
        ids = []
        for level in ("warning", "critical"):
            delivery = deliveries.get(level, {}) if isinstance(deliveries, dict) else {}
            evidence = delivery.get("evidence", {}) if isinstance(delivery, dict) else {}
            if (not isinstance(delivery, dict) or not isinstance(evidence, dict)
                    or delivery.get("status") != "PASS" or evidence.get("acknowledged") is not True):
                return False
            event_id = evidence.get("event_id")
            if not isinstance(event_id, str) or not event_id.startswith("pg94-test-"):
                return False
            ids.append(event_id)
        if len(set(ids)) != 2:
            return False
    return _REQUIRED_CHECKS[stage].issubset(names)


def _windows_path_key(value: Any) -> str:
    return ntpath.normcase(ntpath.normpath(str(value or "").strip()))


def _acl_directory_check(
    acl: dict[str, Any],
    *,
    required_full_control_sids: set[str],
    allowed_sids: set[str],
    allowed_owner_names: set[str],
) -> tuple[str, str]:
    if not acl.get("Exists") or not acl.get("IsDirectory"):
        return "BLOCKED", "Required directory does not exist or is not a directory."
    if acl.get("IsReparsePoint"):
        return "FAIL", "Directory is a reparse point; ACL ancestry cannot be accepted without resolving its target."
    if acl.get("Status") not in {"COLLECTED", "PASS"}:
        return "BLOCKED", "ACL inventory did not return a complete collected record."
    if acl.get("DaclProtected") is not True:
        return "REVIEW_REQUIRED", "PostgreSQL data-directory DACL is inheriting permissions and requires an explicit ancestry review."
    owner = str(acl.get("Owner", "")).strip().lower()
    if owner not in {x.lower() for x in allowed_owner_names}:
        return "REVIEW_REQUIRED", "Directory owner is outside the reviewed owner allowlist."
    rules = acl.get("AccessRules", []) or []
    if not rules:
        return "REVIEW_REQUIRED", "No filesystem access rules were collected."
    seen_full: set[str] = set()
    for rule in rules:
        sid = str(rule.get("Sid") or "")
        access_type = str(rule.get("AccessType", "")).lower()
        rights = str(rule.get("Rights", ""))
        if access_type == "deny":
            return "REVIEW_REQUIRED", "A deny ACE requires manual effective-access review."
        if sid in {"S-1-1-0", "S-1-5-11", "S-1-5-32-545"}:
            return "FAIL", "PostgreSQL data directory grants access to Everyone, Authenticated Users or BUILTIN\\Users."
        if access_type != "allow" or sid not in allowed_sids:
            return "REVIEW_REQUIRED", "An allow ACE references an unexpected or unresolved principal."
        if "FullControl" in rights:
            seen_full.add(sid)
    missing = required_full_control_sids - seen_full
    if missing:
        return "REVIEW_REQUIRED", "A required operating principal does not have an explicit FullControl ACE."
    return "PASS", "Protected directory ACL has the required service/system/administrator access and no unreviewed allow principals."


def inspect_oa1() -> dict[str, Any]:
    directory = report_root() / "OA1"
    all_files = list(directory.glob("*.json")) if directory.is_dir() else []
    initial_files: list[Path] = []
    followup_files: list[Path] = []
    for candidate in all_files:
        try:
            sample = json.loads(candidate.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        workstream = str(sample.get("Workstream", sample.get("stage", "")))
        if workstream == "PG-9.4-OA-1-FollowUp":
            followup_files.append(candidate)
        elif workstream == "PG-9.4-OA-1" or "OverallStatus" in sample:
            initial_files.append(candidate)
    initial_files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    followup_files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    if not initial_files or not followup_files:
        return {"status": "BLOCKED", "detail": "Both current OA-1 initial and follow-up JSON evidence are required.", "evidence": []}

    initial_path, followup_path = initial_files[0], followup_files[0]
    try:
        initial = json.loads(initial_path.read_text(encoding="utf-8-sig"))
        followup = json.loads(followup_path.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        return {"status": "FAILED", "detail": f"Latest OA-1 evidence could not be parsed ({type(exc).__name__}).", "evidence": []}
    initial_host = str(initial.get("Host", {}).get("MachineName", "")).lower()
    followup_host = str(followup.get("Host", {}).get("MachineName", "")).lower()
    if initial_host and followup_host and initial_host != followup_host:
        return {"status": "BLOCKED", "detail": "OA-1 initial and follow-up evidence came from different Windows hosts.", "evidence": []}

    exceptions_path = os.environ.get("PG94_OA1_EXCEPTION_FILE", "").strip()
    exceptions: dict[str, Any] = {}
    if exceptions_path and Path(exceptions_path).is_file():
        try:
            exceptions = json.loads(Path(exceptions_path).read_text(encoding="utf-8-sig"))
        except Exception:
            exceptions = {}
    service_exception = exceptions.get("postgres_service_exception", {})
    acl_exception = exceptions.get("application_data_reader_exception", {})
    current_host = str(followup.get("Host", {}).get("MachineName", "")).strip().lower()
    service_approved = bool(service_exception.get("approved") is True and str(service_exception.get("host_name", "")).strip().lower() == current_host and str(service_exception.get("approved_by", "")).strip() and str(service_exception.get("rationale", "")).strip())
    acl_approved = bool(acl_exception.get("approved") is True and str(acl_exception.get("host_name", "")).strip().lower() == current_host and str(acl_exception.get("approved_by", "")).strip() and str(acl_exception.get("rationale", "")).strip())

    checks = initial.get("Checks", []) or []
    ignored_initial_checks = {"XACIONA PostgreSQL service identity", "Database/application data ACL inventory"}
    other_initial_findings = [
        {"name": str(c.get("Name", "Unknown OA-1 check")), "status": str(c.get("Status", "UNKNOWN")).upper()}
        for c in checks
        if str(c.get("Name", "")) not in ignored_initial_checks and str(c.get("Status", "")).upper() != "PASS"
    ]

    services = followup.get("PostgreSQLServices", []) or []
    running_services = [s for s in services if str(s.get("State", "")).lower() == "running"]
    expected = followup.get("Expected", {}) or {}
    expected_service = str(expected.get("PostgreSQLServiceName", "XacionaPostgreSQL18"))
    expected_account = str(expected.get("PostgreSQLServiceAccount", "xaciona_pgsvc18"))
    expected_data = _windows_path_key(expected.get("PostgreSQLDataDirectory", ""))
    account_values = {expected_account.lower(), (".\\" + expected_account).lower(), (str(followup.get("Host", {}).get("MachineName", "")) + "\\" + expected_account).lower()}
    expected_matches = [
        s for s in services
        if str(s.get("Name", "")).lower() == expected_service.lower()
        and str(s.get("StartName", "")).lower() in account_values
        and str(s.get("State", "")).lower() == "running"
        and _windows_path_key(s.get("DataDirectory")) == expected_data
    ] if expected_data else []
    service_match = len(expected_matches) == 1 and len(running_services) == 1
    service_exception_used = False
    configured_name = str(service_exception.get("service_name", ""))
    configured_account = str(service_exception.get("service_account", ""))
    configured_sid = str(service_exception.get("service_account_sid", ""))
    configured_path = _windows_path_key(service_exception.get("data_directory", ""))
    exception_matches = [
        s for s in services
        if configured_name
        and str(s.get("Name", "")).lower() == configured_name.lower()
        and configured_account
        and str(s.get("StartName", "")).lower() == configured_account.lower()
        and configured_sid
        and str(s.get("StartAccountSid", "")) == configured_sid
        and configured_path
        and _windows_path_key(s.get("DataDirectory")) == configured_path
        and str(s.get("State", "")).lower() == "running"
    ]
    if not service_match and service_approved and len(exception_matches) == 1 and len(running_services) == 1:
        service_match = True
        service_exception_used = True

    # Verify the actual data directory belonging to the running PostgreSQL
    # service, not a documented default that may be stale on this host.
    actual_service = (expected_matches or exception_matches or running_services[:1])
    actual_data_path = _windows_path_key(actual_service[0].get("DataDirectory")) if actual_service else ""
    pg_acls = followup.get("ActualPostgreSQLDataDirectoryAcl", []) or []
    matching_pg_acls = [a for a in pg_acls if _windows_path_key(a.get("Path")) == actual_data_path]
    pg_acl_status = "BLOCKED"
    pg_acl_detail = "The running PostgreSQL service data-directory ACL was not captured."
    if len(matching_pg_acls) == 1 and actual_service:
        acl = matching_pg_acls[0]
        service_sid = str(actual_service[0].get("StartAccountSid", ""))
        user_sid = str(followup.get("Host", {}).get("UserSid", ""))
        system_sid, admins_sid, creator_owner_sid = "S-1-5-18", "S-1-5-32-544", "S-1-3-0"
        allowed_sids = {system_sid, admins_sid, creator_owner_sid, user_sid, service_sid}
        required_sids = {system_sid, admins_sid, service_sid}
        pg_acl_status, pg_acl_detail = _acl_directory_check(
            acl,
            required_full_control_sids=required_sids,
            allowed_sids=allowed_sids,
            allowed_owner_names={"BUILTIN\\Administrators", str(followup.get("Host", {}).get("UserName", "")), str(actual_service[0].get("StartName", ""))},
        )

    app_acls = followup.get("ApplicationDataAcl", []) or []
    app_root = _windows_path_key(followup.get("ApplicationDataResolution", {}).get("SelectedDataDirectory", ""))
    expected_app_paths = {app_root, _windows_path_key(ntpath.join(app_root, "files")), _windows_path_key(ntpath.join(app_root, "uploads_tmp"))} if app_root else set()
    found_app_paths = {_windows_path_key(a.get("Path")) for a in app_acls}
    app_acl_complete = bool(expected_app_paths) and found_app_paths == expected_app_paths and len(app_acls) == 3
    if not app_acl_complete or any(not a.get("Exists") or a.get("IsReparsePoint") or a.get("Status") == "ERROR" for a in app_acls):
        app_acl_status = "BLOCKED"
        app_acl_detail = "One or more resolved application data directories are missing, duplicated, inaccessible or reparse points."
    else:
        user_sid = str(followup.get("Host", {}).get("UserSid", ""))
        system_sid, admins_sid = "S-1-5-18", "S-1-5-32-544"
        group_name = str(acl_exception.get("group_name", ""))
        group_sid = str(acl_exception.get("group_sid", ""))
        approved_app_data = _windows_path_key(acl_exception.get("data_directory", ""))
        app_data_matches_exception = bool(approved_app_data and approved_app_data == app_root)
        group_rules = [
            rule for acl in app_acls for rule in (acl.get("AccessRules", []) or [])
            if group_name and str(rule.get("Identity", "")).lower().endswith("\\" + group_name.lower())
        ]
        other_acl_issue = not bool(app_data_matches_exception) if group_rules else False
        writable_reader_access = False
        broad_app_access = False
        for acl in app_acls:
            for rule in acl.get("AccessRules", []) or []:
                sid = str(rule.get("Sid") or "")
                identity = str(rule.get("Identity", ""))
                is_group = bool(group_name and identity.lower().endswith("\\" + group_name.lower()))
                if is_group:
                    rights = str(rule.get("Rights", ""))
                    if str(rule.get("AccessType", "")).lower() != "allow" or rights != "ReadAndExecute, Synchronize":
                        other_acl_issue = True
                    if any(token in rights.lower() for token in ("write", "modify", "fullcontrol", "delete")):
                        writable_reader_access = True
                    continue
                if sid in {"S-1-1-0", "S-1-5-11", "S-1-5-32-545"}:
                    broad_app_access = True
                if sid not in {system_sid, admins_sid, user_sid} or str(rule.get("AccessType", "")).lower() != "allow":
                    other_acl_issue = True
        allowed_app_owners = {"builtin\\administrators", str(followup.get("Host", {}).get("UserName", "")).lower()}
        if any(str(a.get("Owner", "")).lower() not in allowed_app_owners for a in app_acls):
            other_acl_issue = True
        required_full = {system_sid, admins_sid, user_sid}
        for acl in app_acls:
            full = {str(r.get("Sid")) for r in (acl.get("AccessRules", []) or []) if str(r.get("AccessType", "")).lower() == "allow" and "FullControl" in str(r.get("Rights", ""))}
            if not required_full.issubset(full):
                other_acl_issue = True
        group_data = [g for g in (followup.get("AppAclGroupMembership", []) or []) if str(g.get("Group", "")).lower() == group_name.lower()] if group_name else []
        members = sorted(str(m.get("Name", "")) for g in group_data for m in (g.get("Members", []) or []))
        expected_members = sorted(str(x) for x in (acl_exception.get("members", []) or []))
        exact_group_identity = bool(group_rules) and bool(group_sid) and all(str(r.get("Sid", "")) == group_sid for r in group_rules)
        exact_group_members = bool(group_data) and all(str(g.get("Status", "")).upper() == "PASS" for g in group_data) and members == expected_members
        accepted_rights = str(acl_exception.get("accepted_rights", "ReadAndExecute, Synchronize"))
        group_rights_exact = bool(group_rules) and all(str(r.get("Rights", "")) == accepted_rights and str(r.get("AccessType", "")).lower() == "allow" for r in group_rules)
        acl_exception_matched = bool(group_rules and acl_approved and exact_group_identity and exact_group_members and group_rights_exact and not other_acl_issue)
        if writable_reader_access or broad_app_access:
            app_acl_status = "FAIL"
            app_acl_detail = "Application data is exposed to a read-only-exception group with write-capable rights or to Everyone/Authenticated Users/BUILTIN\\Users; this is a security failure."
        elif other_acl_issue:
            app_acl_status = "REVIEW_REQUIRED"
            app_acl_detail = "Application data ACL contains an unexpected principal, access right or missing required FullControl entry."
        elif group_rules and acl_exception_matched:
            app_acl_status = "PASSED_WITH_APPROVED_EXCEPTIONS"
            app_acl_detail = "Application data ACL is limited to the application owner/system/administrators plus the explicitly approved exact read-only sandbox group and membership."
        elif group_rules:
            app_acl_status = "REVIEW_REQUIRED"
            app_acl_detail = "Sandbox reader access exists but has not been approved against the exact group SID, member list and read-only rights."
        else:
            app_acl_status = "PASS"
            app_acl_detail = "Application data ACLs contain only the current user, SYSTEM and Administrators with required FullControl permissions."

    evidence = [
        {"file": str(initial_path), "sha256": hashlib.sha256(initial_path.read_bytes()).hexdigest(), "status": str(initial.get("OverallStatus", "INCOMPLETE")).upper()},
        {"file": str(followup_path), "sha256": hashlib.sha256(followup_path.read_bytes()).hexdigest(), "status": "COLLECTED"},
    ]
    if exceptions_path and Path(exceptions_path).is_file():
        evidence.append({"file": exceptions_path, "sha256": hashlib.sha256(Path(exceptions_path).read_bytes()).hexdigest(), "status": "EXCEPTION_EVIDENCE"})

    problems = []
    if other_initial_findings:
        problems.append("Initial OA-1 contains failed or incomplete checks outside the explicitly reconciled service and data-ACL inventory checks.")
    if not service_match:
        problems.append("The running PostgreSQL service does not match the documented service identity/path or a precisely approved host exception.")
    if pg_acl_status != "PASS":
        problems.append("The actual running PostgreSQL data-directory ACL did not pass the allowlist/required-principal review.")
    if app_acl_status not in {"PASS", "PASSED_WITH_APPROVED_EXCEPTIONS"}:
        problems.append("Application data ACLs require remediation or exact explicit read-only access approval.")
    if pg_acl_status == "FAIL" or app_acl_status == "FAIL":
        final_status = "FAILED"
    elif other_initial_findings or not service_match or pg_acl_status != "PASS" or app_acl_status not in {"PASS", "PASSED_WITH_APPROVED_EXCEPTIONS"}:
        final_status = "INCOMPLETE"
    elif app_acl_status == "PASSED_WITH_APPROVED_EXCEPTIONS" or service_exception_used:
        final_status = "PASSED_WITH_APPROVED_EXCEPTIONS"
    else:
        final_status = "PASSED"
    return {
        "status": final_status,
        "detail": " ".join(problems) if problems else "Both OA-1 reports match the same host; the actual running PostgreSQL data ACL and all three application data ACLs passed the scoped identity/access review.",
        "service_configuration_acceptable": service_match,
        "service_exception_approved_and_matched": service_exception_used,
        "postgresql_data_acl_status": pg_acl_status,
        "postgresql_data_acl_detail": pg_acl_detail,
        "application_data_acl_status": app_acl_status,
        "application_data_acl_detail": app_acl_detail,
        "application_data_reader_exception_approved_and_matched": app_acl_status == "PASSED_WITH_APPROVED_EXCEPTIONS",
        "other_initial_findings": other_initial_findings,
        "evidence": evidence,
    }


def run_oa6(operator_signoff: str = "", approve_final: bool = False,
            reviewed_evidence_sha256: str = "", approved_at_utc: str = "") -> dict[str, Any]:
    stage_data: dict[str, Any] = {"OA1": inspect_oa1()}
    evidence: list[dict[str, Any]] = []
    selected_hashes: dict[str, str] = {}
    drill_inputs = None
    now = datetime.now(timezone.utc)
    try:
        max_age = int(os.environ.get("PG94_EVIDENCE_MAX_AGE_SECONDS", ""))
    except ValueError:
        max_age = 0
    stamps = {}
    for stage in ("OA2", "OA3", "OA4", "OA5"):
        files = latest_files(stage)
        if not files:
            stage_data[stage] = {"status": "BLOCKED", "detail": f"No {stage} report is available."}
            continue
        selected = files[0]
        try:
            raw = selected.read_bytes()
            data = json.loads(raw)
            status = "PASSED" if _validate_stage_report(stage, data) else "INCOMPLETE"
            expected_target = evidence_target()
            snapshot = data.get("database_snapshot") if isinstance(data, dict) else None
            if isinstance(data, dict):
                stamps[stage] = data.get("generated_utc")
            if (not expected_target or not isinstance(data, dict) or data.get("target") != expected_target
                    or max_age <= 0 or not evidence_time_valid(data.get("generated_utc"), now, max_age)
                    or (stage != "OA5" and (not isinstance(snapshot, dict)
                        or snapshot.get("database") != expected_target["database"]
                        or snapshot.get("system_identifier") != expected_target["system_identifier"]
                        or snapshot.get("user") != expected_target["role"]))):
                status = "INCOMPLETE"
            selected_hashes[stage] = hashlib.sha256(raw).hexdigest()
            if stage == "OA5":
                drill_inputs = data.get("input_sha256") if isinstance(data, dict) else None
            stage_data[stage] = {"status": status, "report": str(selected)}
            evidence.append({"stage": stage, "file": str(selected), "sha256": selected_hashes[stage], "status": status})
        except Exception as exc:
            stage_data[stage] = {"status": "FAILED", "error_type": type(exc).__name__}
    if set(selected_hashes) != {"OA2", "OA3", "OA4", "OA5"} or not isinstance(drill_inputs, dict) or any(drill_inputs.get(s) != selected_hashes.get(s) for s in ("OA2", "OA3", "OA4")):
        stage_data["OA5"]["status"] = "INCOMPLETE"
        stage_data["OA5"]["detail"] = "OA-5 input hashes must match the selected OA-2, OA-3 and OA-4 reports. Rerun OA-5 after collecting them."
    elif (not evidence_time_valid(stamps.get("OA5"), now, max_age)
          or any(not evidence_time_valid(stamps.get(s),
                 datetime.fromisoformat(stamps["OA5"].replace("Z", "+00:00")), max_age)
                 for s in ("OA2", "OA3", "OA4"))):
        stage_data["OA5"]["status"] = "INCOMPLETE"
        stage_data["OA5"]["detail"] = "OA-5 must follow its fresh upstream reports."
    for e in stage_data["OA1"].get("evidence", []):
        evidence.append({"stage": "OA1", **e})
    all_pass = all(stage_data.get(s, {}).get("status") in {"PASSED", "PASSED_WITH_APPROVED_EXCEPTIONS"} for s in ("OA1", "OA2", "OA3", "OA4", "OA5"))
    from tools.database_migration.pg94_evidence_binding import review_digest
    review_sha256 = review_digest(evidence_target(), stage_data["OA1"].get("evidence", []), selected_hashes)
    binding_ok = bool(reviewed_evidence_sha256) and reviewed_evidence_sha256 == review_sha256
    approval_time = _aware_time(approved_at_utc)
    time_ok = bool(approval_time and approval_time <= now
                   and all(_aware_time(stamps.get(s)) and _aware_time(stamps[s]) <= approval_time
                           for s in ("OA2", "OA3", "OA4", "OA5")))
    if not operator_signoff.strip():
        signoff_status = "PENDING_OPERATOR_SIGNOFF"
    elif not approve_final:
        signoff_status = "IDENTITY_RECORDED_APPROVAL_PENDING"
    elif not all_pass or not binding_ok or not time_ok:
        signoff_status = "APPROVAL_BLOCKED_BY_EVIDENCE"
    else:
        signoff_status = "APPROVED_BY_OPERATOR"
    final = "PASSED" if all_pass and operator_signoff.strip() and approve_final and binding_ok and time_ok else "INCOMPLETE"
    checks = [outcome(f"{stage} consolidated evidence", data.get("status", "BLOCKED"), str(data.get("detail", data.get("report", data.get("error_type", "No evidence."))))) for stage, data in stage_data.items()]
    signoff_ok = bool(operator_signoff.strip() and approve_final and all_pass and binding_ok and time_ok)
    checks.append(outcome("Operator sign-off", "PASS" if signoff_ok else "BLOCKED", "Operator explicitly approved PG-9.4 acceptance; production cutover remains unauthorized." if signoff_ok else "An operator identity, explicit approval, timezone-aware timestamp and reviewed evidence digest are required."))
    payload = {
        "schema_version": SCHEMA_VERSION, "stage": "OA6", "generated_utc": utc_now(),
        "target": evidence_target(),
        "review_sha256": review_sha256,
        "evidence_validation": {"max_age_seconds": max_age, "validated_at_utc": now.isoformat(),
                                "upstream_hashes_match": set(selected_hashes) == {"OA2", "OA3", "OA4", "OA5"}
                                and isinstance(drill_inputs, dict) and all(drill_inputs.get(s) == selected_hashes.get(s)
                                for s in ("OA2", "OA3", "OA4"))},
        "overall_status": final, "checks": checks, "stage_status": stage_data,
        "evidence_index": evidence, "failed_check_register": [x for x in checks if x["status"] not in {"PASS", "PASSED", "PASSED_WITH_APPROVED_EXCEPTIONS"}],
        "operator_signoff": {"operator": operator_signoff.strip() or None, "status": signoff_status,
                             "approved_at_utc": approval_time.isoformat() if signoff_ok else None,
                             "approval_granted": signoff_ok, "reviewed_evidence_sha256":
                             reviewed_evidence_sha256 if isinstance(reviewed_evidence_sha256, str)
                             and len(reviewed_evidence_sha256) == 64
                             and all(c in "0123456789abcdef" for c in reviewed_evidence_sha256) else ""},
        "cutover_authorized": False,
        "safety": {"production_sqlite_modified": False, "production_backend_switched": False, "postgresql_migrations_applied": False, "services_changed": False},
    }
    return payload


def run_stage(stage: str, operator_signoff: str = "", approve_final: bool = False,
              reviewed_evidence_sha256: str = "", approved_at_utc: str = "") -> dict[str, Any]:
    if stage == "OA2":
        return run_oa2()
    if stage == "OA3":
        return run_oa3()
    if stage == "OA4":
        return run_oa4()
    if stage == "OA5":
        return run_oa5()
    if stage == "OA6":
        return run_oa6(operator_signoff, approve_final, reviewed_evidence_sha256, approved_at_utc)
    raise ValueError(f"Unsupported stage: {stage}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run XACIONA PG-9.4 OA-2 through OA-6 read-only operational acceptance checks.")
    parser.add_argument("--stage", choices=["all", *STAGES], default="all")
    parser.add_argument("--operator-signoff", default=os.environ.get("PG94_OPERATOR_SIGNOFF", ""))
    parser.add_argument("--approve-final", action="store_true", help="Record explicit operator acceptance of PG-9.4 after all gates pass; does not authorize PG-10 cutover.")
    parser.add_argument("--reviewed-evidence-sha256", default="", help="Exact OA-6 evidence digest reviewed by the owner.")
    parser.add_argument("--approved-at-utc", default="", help="Owner-recorded timezone-aware approval timestamp.")
    args = parser.parse_args(argv)
    sequence = ["OA2", "OA3", "OA4", "OA5", "OA6"] if args.stage == "all" else [args.stage]
    last_payload: dict[str, Any] | None = None
    for stage in sequence:
        try:
            payload = run_stage(stage, args.operator_signoff, args.approve_final, args.reviewed_evidence_sha256, args.approved_at_utc)
        except Exception as exc:
            payload = {
                "schema_version": SCHEMA_VERSION, "stage": stage, "generated_utc": utc_now(),
                "overall_status": "FAILED", "checks": [outcome("Stage execution", "FAIL", f"Stage aborted safely ({type(exc).__name__}); sensitive exception details were suppressed.")],
                "safety": {"service_changes": False, "database_writes": False, "backend_switch": False},
            }
        json_path, md_path = write_report(stage, payload)
        last_payload = payload
        print(f"{stage}: {payload.get('overall_status', 'UNKNOWN')}")
        print(f"  JSON: {json_path}")
        print(f"  Markdown: {md_path}")
    return 0 if last_payload and last_payload.get("overall_status") == "PASSED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
