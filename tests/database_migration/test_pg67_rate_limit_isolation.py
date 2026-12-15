from __future__ import annotations

import hashlib

from tools.database_migration.pg6_runtime_acceptance import _tracked_rate_limit_fingerprint


def test_tracker_records_scope_and_hmac_hash_without_retaining_raw_key() -> None:
    raw_key = "sensitive-user-or-client-identifier"
    seen: set[tuple[str, str]] = set()

    def fingerprint(scope: str, raw: str) -> str:
        return hashlib.sha256(f"{scope}\0{raw}".encode()).hexdigest()

    tracked = _tracked_rate_limit_fingerprint(fingerprint, seen)
    result = tracked("upload_start_user", raw_key)

    assert result == fingerprint("upload_start_user", raw_key)
    assert seen == {("upload_start_user", result)}
    assert raw_key not in repr(seen)


def test_tracker_records_each_scope_hash_pair_once() -> None:
    seen: set[tuple[str, str]] = set()
    tracked = _tracked_rate_limit_fingerprint(lambda scope, raw: f"hash-{scope}-{raw}", seen)

    first = tracked("upload_start_user", "user-1")
    second = tracked("source_request_budget", "127.0.0.0/24")
    tracked("upload_start_user", "user-1")

    assert first == "hash-upload_start_user-user-1"
    assert second == "hash-source_request_budget-127.0.0.0/24"
    assert seen == {
        ("upload_start_user", first),
        ("source_request_budget", second),
    }
