"""Canonical digest for the exact OA-6 evidence set reviewed by the owner."""
import hashlib
import json


def review_digest(target: dict, oa1_evidence: list, stage_hashes: dict) -> str:
    payload = {"target": target, "oa1_evidence": oa1_evidence, "stage_sha256": stage_hashes}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode("utf-8")).hexdigest()
