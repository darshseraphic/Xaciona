from __future__ import annotations

from . import main as core

async def security(request: core.Request, call_next):
    # Block cross-site writes: a page on another origin must not be able to act as the user.
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if origin and core.urlparse(origin).netloc != request.headers.get("host"):
            return core.JSONResponse({"detail": "Cross-origin request blocked"}, status_code=403)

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
                    return core.JSONResponse(
                        {"detail": "Administrator two-factor authentication is required before using XACIONA.",
                         "code": "ADMIN_2FA_REQUIRED"},
                        status_code=403,
                        headers={"Cache-Control": "no-store"},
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
                return core.JSONResponse(
                    {"detail": "Too many requests. Try again in a little while."},
                    status_code=429, headers={"Retry-After": str(retry), "Cache-Control": "no-store"},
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
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "DENY")
    if not request.url.path.startswith("/api/files/"):
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' blob:; connect-src 'self' ws: wss:; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
    return response

