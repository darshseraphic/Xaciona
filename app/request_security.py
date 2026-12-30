"""Host, origin, CSRF, and first-run bootstrap security primitives.

The middleware is deliberately implemented as ASGI middleware so the same
Host allowlist applies to normal HTTP requests and WebSocket handshakes.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import re
import secrets
from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import PlainTextResponse
from .audit import record_standalone_event
import logging
import threading
from starlette.types import ASGIApp, Receive, Scope, Send

CSRF_COOKIE = "oc_csrf"
CSRF_HEADER = "x-xaciona-csrf"
SETUP_TOKEN_HEADER = "x-xaciona-setup-token"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
DEFAULT_ALLOWED_HOSTS = ("localhost", "127.0.0.1", "::1", "xaciona.local")
_runtime_hosts: set[str] = set()
_runtime_hosts_lock = threading.Lock()


def runtime_hosts():
    with _runtime_hosts_lock:
        return tuple(_runtime_hosts)


def set_runtime_host(address, enabled):
    """Register a single verified LAN IP while its listener is active."""
    ip = ipaddress.ip_address(address)
    if ip.version != 4 or not any(ip in ipaddress.ip_network(n) for n in
                                  ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("A private IPv4 address is required")
    with _runtime_hosts_lock:
        if enabled:
            _runtime_hosts.add(str(ip))
        else:
            _runtime_hosts.discard(str(ip))
_HOST_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$", re.IGNORECASE)


def _normalize_hostname(value: str) -> str:
    value = value.rstrip(".").lower()
    if not value:
        raise ValueError("empty hostname")
    try:
        return ipaddress.ip_address(value).compressed.lower()
    except ValueError:
        try:
            ascii_value = value.encode("idna").decode("ascii").lower()
        except UnicodeError as exc:
            raise ValueError("invalid hostname") from exc
        if len(ascii_value) > 253 or any(not _HOST_LABEL_RE.fullmatch(label) for label in ascii_value.split(".")):
            raise ValueError("invalid hostname")
        return ascii_value


def _parse_authority(value: str) -> tuple[str, int | None]:
    """Parse a Host/authority header without accepting userinfo or URL paths."""
    if not value or value != value.strip() or any(ord(ch) < 33 or ord(ch) == 127 for ch in value):
        raise ValueError("invalid authority")
    if any(ch in value for ch in "/\\?#@"):
        raise ValueError("invalid authority")
    try:
        parsed = urlsplit("//" + value)
        hostname = parsed.hostname
        port = parsed.port  # validates range and syntax
    except ValueError as exc:
        raise ValueError("invalid authority") from exc
    if not hostname or parsed.username is not None or parsed.password is not None or parsed.path:
        raise ValueError("invalid authority")
    return _normalize_hostname(hostname), port


def _header_values(scope: Scope, name: str) -> list[str]:
    key = name.lower().encode("ascii")
    values: list[str] = []
    for header_name, header_value in scope.get("headers", []):
        if header_name.lower() == key:
            try:
                values.append(header_value.decode("latin-1"))
            except Exception:
                values.append("")
    return values


def configured_allowed_hosts(raw: str | None = None) -> tuple[str, ...]:
    """Return normalized host patterns. Wildcards are opt-in and narrowly scoped."""
    include_runtime = raw is None
    if raw is None:
        raw = os.environ.get("XACIONA_ALLOWED_HOSTS", ",".join(DEFAULT_ALLOWED_HOSTS))
    values = [part.strip() for part in raw.split(",") if part.strip()]
    if not values:
        values = list(DEFAULT_ALLOWED_HOSTS)
    normalized: list[str] = []
    for item in values:
        if item == "*":
            raise ValueError("XACIONA_ALLOWED_HOSTS cannot contain a global wildcard")
        if item.startswith("*."):
            suffix = _normalize_hostname(item[2:])
            pattern = "*." + suffix
        else:
            # IPv6 may be configured either as ::1 or [::1]. Ports do not belong
            # in this list; the application validates the hostname separately.
            unwrapped = item[1:-1] if item.startswith("[") and item.endswith("]") else item
            try:
                address = ipaddress.ip_address(unwrapped)
                pattern = address.compressed.lower()
            except ValueError:
                hostname, port = _parse_authority(item)
                if port is not None:
                    raise ValueError("XACIONA_ALLOWED_HOSTS entries must not include ports")
                pattern = hostname
        if pattern not in normalized:
            normalized.append(pattern)
    if include_runtime:
        normalized.extend(host for host in runtime_hosts() if host not in normalized)
    return tuple(normalized)


def host_allowed(scope: Scope, allowed_hosts: tuple[str, ...] | list[str]) -> bool:
    values = _header_values(scope, "host")
    if len(values) != 1:
        return False
    try:
        hostname, _port = _parse_authority(values[0])
    except ValueError:
        return False
    for pattern in allowed_hosts:
        if pattern.startswith("*."):
            suffix = pattern[1:]
            if hostname.endswith(suffix) and hostname != pattern[2:]:
                return True
        elif hostname == pattern:
            return True
    return False


class AllowedHostMiddleware:
    """Reject invalid/unknown Host values for HTTP and WebSocket before routing."""

    def __init__(self, app: ASGIApp, allowed_hosts: tuple[str, ...] | list[str] | None = None):
        self.app = app
        self.allowed_hosts = tuple(allowed_hosts or configured_allowed_hosts())

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        if host_allowed(scope, self.allowed_hosts + runtime_hosts()):
            await self.app(scope, receive, send)
            return
        client = scope.get("client") or ("", 0)
        try:
            record_standalone_event(
                event_type="host_header_rejected", result="denied", source_hint=str(client[0] or ""),
                metadata={"reason": "host_not_allowlisted", "scope_type": scope.get("type", "unknown")},
                severity="high",
            )
        except Exception:
            logging.getLogger("xaciona.security.audit").exception("Could not record a rejected Host header")
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008, "reason": "Invalid host"})
            return
        response = PlainTextResponse("Invalid host header", status_code=400, headers={"Cache-Control": "no-store"})
        await response(scope, receive, send)


def _effective_scheme(scope: Scope) -> str:
    scheme = str(scope.get("scheme") or "http").lower()
    if scheme == "ws":
        return "http"
    if scheme == "wss":
        return "https"
    return scheme


def _effective_origin(scope: Scope) -> tuple[str, str, int] | None:
    hosts = _header_values(scope, "host")
    if len(hosts) != 1:
        return None
    try:
        hostname, port = _parse_authority(hosts[0])
    except ValueError:
        return None
    scheme = _effective_scheme(scope)
    if scheme not in {"http", "https"}:
        return None
    return scheme, hostname, port if port is not None else (443 if scheme == "https" else 80)


def _parse_url_origin(value: str, *, origin_header: bool) -> tuple[str, str, int] | None:
    if not value or value != value.strip() or any(ord(ch) < 33 or ord(ch) == 127 for ch in value):
        return None
    try:
        parsed = urlsplit(value)
        scheme = parsed.scheme.lower()
        if scheme not in {"http", "https"} or not parsed.netloc:
            return None
        if parsed.username is not None or parsed.password is not None:
            return None
        if origin_header and (parsed.path or parsed.query or parsed.fragment):
            return None
        hostname = parsed.hostname
        if not hostname:
            return None
        normalized = _normalize_hostname(hostname)
        port = parsed.port
        if port is None:
            port = 443 if scheme == "https" else 80
        return scheme, normalized, port
    except (ValueError, UnicodeError):
        return None


def same_origin_request(scope: Scope, *, require_origin_header: bool = False) -> bool:
    """Validate a single same-origin Origin, or Referer only when Origin is absent."""
    expected = _effective_origin(scope)
    if expected is None:
        return False
    origins = _header_values(scope, "origin")
    if origins:
        if len(origins) != 1:
            return False
        supplied = _parse_url_origin(origins[0], origin_header=True)
        return supplied == expected
    if require_origin_header:
        return False
    referers = _header_values(scope, "referer")
    if len(referers) != 1:
        return False
    supplied = _parse_url_origin(referers[0], origin_header=False)
    return supplied == expected


def has_origin_or_referer(scope: Scope) -> bool:
    return bool(_header_values(scope, "origin") or _header_values(scope, "referer"))


def csrf_token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def valid_csrf_pair(cookie_value: str | None, header_value: str | None, stored_hash: str | None) -> bool:
    if not cookie_value or not header_value or not stored_hash:
        return False
    if len(cookie_value) > 256 or len(header_value) > 256:
        return False
    if not hmac.compare_digest(cookie_value, header_value):
        return False
    candidate = csrf_token_hash(header_value)
    return hmac.compare_digest(candidate, stored_hash)


def set_csrf_cookie(response, token: str, *, secure: bool, max_age: int) -> None:
    response.set_cookie(
        CSRF_COOKIE, token, max_age=max_age, httponly=False, samesite="strict",
        secure=secure, path="/",
    )


def clear_csrf_cookie(response, *, secure: bool) -> None:
    response.delete_cookie(CSRF_COOKIE, path="/", samesite="strict", secure=secure)


def configured_setup_token() -> str | None:
    value = os.environ.get("XACIONA_SETUP_TOKEN", "")
    if not value:
        return None
    if len(value.encode("utf-8")) < 32:
        raise RuntimeError("XACIONA_SETUP_TOKEN must contain at least 32 bytes of high-entropy secret material")
    return value


def setup_remote_access_enabled() -> bool:
    return os.environ.get("XACIONA_SETUP_ALLOW_REMOTE", "false").strip().lower() in {"1", "true", "yes", "on"}


def setup_request_is_loopback(request: Request, peer_address: str | None = None) -> bool:
    peer = peer_address or (request.client.host if request.client else "")
    try:
        return ipaddress.ip_address(peer).is_loopback
    except ValueError:
        return False


def setup_token_matches(request: Request) -> bool:
    configured = configured_setup_token()
    presented = request.headers.get(SETUP_TOKEN_HEADER, "")
    return bool(configured and presented and hmac.compare_digest(configured, presented))


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)
