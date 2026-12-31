"""WebSocket transport budgets and deployment-wide admission settings."""
from __future__ import annotations

import os
import time

WS_MAX_MESSAGE_BYTES = 32 * 1024
WS_USER_CONNECTIONS = 5
WS_SESSION_CONNECTIONS = 3
WS_OUTBOUND_QUEUE_SIZE = 100
WS_OUTBOUND_QUEUE_BYTES = 4 * 1024 * 1024


def _send_timeout() -> float:
    try:
        value = float(os.environ.get("XACIONA_WS_SEND_TIMEOUT_SECONDS", "5"))
    except ValueError:
        raise RuntimeError("Invalid XACIONA_WS_SEND_TIMEOUT_SECONDS") from None
    if not 0.1 <= value <= 30:
        raise RuntimeError("XACIONA_WS_SEND_TIMEOUT_SECONDS must be between 0.1 and 30")
    return value


WS_SEND_TIMEOUT = _send_timeout()


class TokenBucket:
    """Monotonic, connection-local budget. No database or network access."""

    def __init__(self, capacity: int, period: float, clock=time.monotonic):
        self.capacity = capacity
        self.rate = capacity / period
        self.clock = clock
        self.tokens = float(capacity)
        self.updated = clock()

    def consume(self) -> bool:
        now = self.clock()
        self.tokens = min(self.capacity, self.tokens + max(0, now - self.updated) * self.rate)
        self.updated = max(now, self.updated)
        if self.tokens < 1:
            return False
        self.tokens -= 1
        return True


def shared_connections_enabled() -> bool:
    value = os.environ.get("XACIONA_WS_SHARED_CONNECTIONS", "0").strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off", ""}:
        return False
    raise RuntimeError("Invalid XACIONA_WS_SHARED_CONNECTIONS setting")


def validate_worker_configuration(redis_available: bool) -> None:
    try:
        workers = int(os.environ.get("WEB_CONCURRENCY", "1"))
    except ValueError:
        raise RuntimeError("Invalid WEB_CONCURRENCY setting") from None
    if workers < 1:
        raise RuntimeError("Invalid WEB_CONCURRENCY setting")
    shared = shared_connections_enabled()
    if workers > 1 and not shared:
        raise RuntimeError("Multiple workers require XACIONA_WS_SHARED_CONNECTIONS and Redis")
    if shared and not redis_available:
        raise RuntimeError("Shared WebSocket admission requires available Redis")
