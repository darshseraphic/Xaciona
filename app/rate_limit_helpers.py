from __future__ import annotations

from . import main as core

def _rate_limit_reject(retry_after: int, detail: str = "Too many attempts. Try again in a little while.") -> None:
    retry = max(1, int(retry_after))
    raise core.HTTPException(429, detail, headers={"Retry-After": str(retry), "Cache-Control": "no-store"})

def _request_budget_or_429(scope: str, key: str, limit: int, period: int,
                           source_hint: str | None = None,
                           detail: str = "Too many requests. Try again in a little while.") -> None:
    retry = core.consume_request_budget(scope, key, limit, period, source_hint=source_hint)
    if retry:
        _rate_limit_reject(retry, detail)

def _login_failure_rules(ip: str, username: str) -> list[tuple[str, str, int, int]]:
    normalized = username.strip().casefold()[:64]
    return [
        ("login_pair_failures", f"{ip}|{normalized}", 5, 600),
        ("login_account_failures", normalized, 10, 900),
    ]

def _account_failure_rules(prefix: str, ip: str, user_id: int, pair_period: int) -> list[tuple[str, str, int, int]]:
    return [
        (f"{prefix}_pair_failures", f"{ip}|{user_id}", 5, pair_period),
        (f"{prefix}_account_failures", str(user_id), 10, 900),
    ]


def _totp_failure_rules(ip: str, user_id: int) -> list[tuple[str, str, int, int]]:
    return _account_failure_rules("totp", ip, user_id, 600)


def _reauth_failure_rules(ip: str, user_id: int) -> list[tuple[str, str, int, int]]:
    return _account_failure_rules("reauth", ip, user_id, 900)

def _check_failure_limit(rules: list[tuple[str, str, int, int]],
                          detail: str = "Too many attempts. Try again in a little while.") -> None:
    retry = core.check_failure_rules([(scope, key) for scope, key, _, _ in rules])
    if retry:
        _rate_limit_reject(retry, detail)

def _record_failed_verification(rules: list[tuple[str, str, int, int]],
                                request: core.Request, actor_user_id: int | None = None) -> int:
    return core.record_failures(rules, source_hint=core._request_ip(request), actor_user_id=actor_user_id)

def _clear_failed_verification(rules: list[tuple[str, str, int, int]]) -> None:
    core.clear_failure_buckets((scope, key) for scope, key, _, _ in rules)

def _check_reauth_allowed(request: core.Request, user_id: int) -> list[tuple[str, str, int, int]]:
    rules = _reauth_failure_rules(core._request_ip(request), user_id)
    _check_failure_limit(rules, "Too many security verification attempts. Try again later.")
    return rules
