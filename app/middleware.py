from __future__ import annotations

from . import main as core
from .request_security import SAFE_METHODS, same_origin_request, has_origin_or_referer, valid_csrf_pair
import uuid

async def security(request: core.Request, call_next):
    request.state.audit_correlation_id = uuid.uuid4().hex

    def record_rejection(event_type: str, reason: str, actor_user_id: int | None = None, severity: str | None = None) -> None:
        try:
            source = core._mask_security_address(core._request_ip(request))
            with core.db() as audit_conn:
                recent = audit_conn.execute(
                    "SELECT 1 FROM security_audit_events WHERE event_type=? AND source_hint=? AND created_at>=? LIMIT 1",
                    (event_type, source, core.now() - 60),
                ).fetchone()
                if not recent:
                    core._audit_security_event(
                        audit_conn, request, event_type=event_type, result="denied",
                        actor_user_id=actor_user_id, action_scope="request.security.boundary",
                        metadata={"reason": reason, "method": request.method.upper(), "path": request.url.path},
                        severity=severity,
                    )
        except Exception:
            core.logger.exception("Could not record security rejection %s", event_type)

    # Unsafe browser requests must prove same-origin intent. Authenticated writes
    # additionally require a per-session synchronizer token in both cookie and header.
    if request.method.upper() not in SAFE_METHODS:
        has_origin = has_origin_or_referer(request.scope)
        origin_ok = same_origin_request(request.scope)
        if has_origin and not origin_ok:
            record_rejection("origin_check_failed", "origin_or_referer_mismatch")
            return core.JSONResponse(
                {"detail": "Cross-origin request blocked.", "code": "ORIGIN_CHECK_FAILED"},
                status_code=403, headers={"Cache-Control": "no-store", "X-Xaciona-Request-ID": request.state.audit_correlation_id},
            )

        session_context = None
        session_cookie = request.cookies.get(core.COOKIE)
        if session_cookie:
            try:
                session_context = core.auth_context_from_token(session_cookie, touch=False)
            except Exception:
                session_context = None

        if session_context:
            session_hash = session_context["session"].get("csrf_token_hash")
            csrf_cookie = request.cookies.get(core.CSRF_COOKIE)
            csrf_header = request.headers.get(core.CSRF_HEADER)
            if not valid_csrf_pair(csrf_cookie, csrf_header, session_hash):
                code = "CSRF_BOOTSTRAP_REQUIRED" if not session_hash else "CSRF_TOKEN_INVALID"
                record_rejection("csrf_token_invalid", "csrf_pair_missing_or_invalid", int(session_context["user"]["id"]))
                return core.JSONResponse(
                    {"detail": "CSRF verification failed. Refresh the application or sign in again.", "code": code},
                    status_code=403, headers={"Cache-Control": "no-store", "X-Xaciona-Request-ID": request.state.audit_correlation_id},
                )
        elif not origin_ok:
            # Unauthenticated operations (login, signup, setup and join-request
            # flows) must carry a valid same-origin Origin or Referer.
            record_rejection("origin_check_failed", "same_origin_context_required")
            return core.JSONResponse(
                {"detail": "A valid same-origin Origin or Referer is required.", "code": "ORIGIN_REQUIRED"},
                status_code=403, headers={"Cache-Control": "no-store", "X-Xaciona-Request-ID": request.state.audit_correlation_id},
            )

    # Record attempts to enter administrator APIs without an administrator
    # session. The route dependencies still enforce access; this only adds an
    # audit trail and uses source-level deduplication to avoid log flooding.
    if request.url.path.startswith("/api/admin/"):
        token = request.cookies.get(core.COOKIE)
        try:
            admin_context = core.auth_context_from_token(token, touch=False) if token else None
        except Exception:
            admin_context = None
        if not admin_context:
            record_rejection(
                "unauthenticated_admin_route_access", "valid_admin_session_required",
                severity="medium",
            )
        elif not admin_context["user"].get("is_admin"):
            record_rejection(
                "administrator_route_access_denied", "administrator_role_required",
                int(admin_context["user"]["id"]), severity="high",
            )

    # Global administrator accounts without authenticator 2FA are held in a
    # restricted enrollment state. Enforce this before route dependencies so
    # endpoints that use current_session_context directly are gated too.
    if request.url.path.startswith("/api/") and (request.method.upper(), request.url.path) not in core.ADMIN_2FA_ALLOWLIST:
        session_token = request.cookies.get(core.COOKIE)
        if session_token:
            try:
                auth_context = core.auth_context_from_token(session_token, touch=False)
            except Exception:
                auth_context = None
            if auth_context:
                account = auth_context["user"]
                if account.get("is_admin") and not core._user_totp_ready(account):
                    record_rejection("administrator_2fa_required", "administrator_totp_enrollment_required", int(account["id"]))
                    return core.JSONResponse(
                        {"detail": "Administrator two-factor authentication is required before using XACIONA.",
                         "code": "ADMIN_2FA_REQUIRED"},
                        status_code=403,
                        headers={"Cache-Control": "no-store", "X-Xaciona-Request-ID": request.state.audit_correlation_id},
                    )

    # Cheap source-level checks run before FastAPI parses JSON request bodies or
    # performs Argon2 verification. Auth routes fail closed if limiter storage is
    # unavailable; rate limiting is never silently bypassed.
    path = request.url.path
    method = request.method.upper()
    ip = core._request_ip(request)
    request_rules: list[tuple[str, str, int, int]] = []
    if method == "POST" and path == "/api/setup":
        request_rules = [("setup_source", ip, 5, 900)]
    elif method == "POST" and path == "/api/login":
        request_rules = [("login_source", ip, 30, 300)]
    elif method == "POST" and path == "/api/login/2fa":
        request_rules = [("totp_source", ip, 30, 300)]
    elif method == "POST" and path == "/api/signup":
        request_rules = [("signup_source", ip, 5, 1800), ("signup_daily_source", ip, 20, 86400)]
    elif method == "POST" and path == "/api/join-request/status":
        request_rules = [("join_status_source", ip, 30, 60)]
    elif method == "POST" and path == "/api/join-request/resubmit":
        request_rules = [("join_resubmit_source", ip, 10, 1800)]
    elif method in {"POST", "PATCH", "DELETE"} and (
        path in {
            "/api/me/password", "/api/me/delete", "/api/me/deactivate",
            "/api/me/totp/setup", "/api/me/totp/enable", "/api/me/totp/disable",
            "/api/me/totp/recovery-codes/regenerate", "/api/me/security/verify",
            "/api/me/sessions/revoke-others",
        }
        or (method == "DELETE" and path.startswith("/api/me/sessions/"))
    ):
        request_rules = [("sensitive_source", ip, 20, 900)]

    try:
        for scope, key, limit, period in request_rules:
            retry = await core.run_in_threadpool(
                core.consume_request_budget, scope, key, limit, period, source_hint=ip
            )
            if retry:
                record_rejection("request_rate_limited", "source_request_budget_exceeded")
                return core.JSONResponse(
                    {"detail": "Too many requests. Try again in a little while."},
                    status_code=429, headers={"Retry-After": str(retry), "Cache-Control": "no-store", "X-Xaciona-Request-ID": request.state.audit_correlation_id},
                )

        # Signup accepts a base64 profile image, so cap the actual streamed body
        # instead of trusting Content-Length. This also covers chunked requests.
        if method == "POST" and path == "/api/signup":
            declared_length = request.headers.get("content-length")
            if declared_length is not None:
                try:
                    declared_length_value = int(declared_length)
                except ValueError:
                    return core.JSONResponse({"detail": "Invalid request length."}, status_code=400)
                if declared_length_value < 0 or declared_length_value > core.MAX_SIGNUP_BODY_BYTES:
                    return core.JSONResponse({"detail": "The signup request is too large."}, status_code=413)

            async def read_signup_body_bounded() -> core.JSONResponse | None:
                body = bytearray()
                async for part in request.stream():
                    if len(body) + len(part) > core.MAX_SIGNUP_BODY_BYTES:
                        return core.JSONResponse(
                            {"detail": "The signup request is too large."}, status_code=413,
                            headers={"Cache-Control": "no-store"},
                        )
                    body.extend(part)
                # Starlette's BaseHTTPMiddleware uses _CachedRequest; setting
                # _body tells its downstream receive wrapper to replay the
                # bounded bytes rather than an already-consumed empty stream.
                request._body = bytes(body)
                return None

            if core._signup_body_semaphore is not None:
                async with core._signup_body_semaphore:
                    body_error = await read_signup_body_bounded()
            else:
                body_error = await read_signup_body_bounded()
            if body_error is not None:
                return body_error
    except Exception:
        core.logger.exception("Persistent rate-limit service failed while processing %s", path)
        return core.JSONResponse(
            {"detail": "Security protection is temporarily unavailable. Please try again shortly."},
            status_code=503, headers={"Cache-Control": "no-store"},
        )

    response = await call_next(request)
    # Static assets referenced with an explicit version query are immutable for
    # that version. This prevents every refresh from revalidating CSS and JS and
    # keeps the login screen's critical styling available from the browser cache.
    if request.url.path.startswith("/static/"):
        if request.query_params.get("v"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers.setdefault("Cache-Control", "public, max-age=3600")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "DENY")
    if not request.url.path.startswith("/api/files/"):
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' blob:; connect-src 'self' ws: wss:; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
    return response

