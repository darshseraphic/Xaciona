"""Validate cutover evidence and decide the safe rollback path. No service control."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import uuid
from pathlib import Path

from tools.database_backup.storage import checked_path, protected_directory, protected_file, sha256

STEPS = ("preflight", "maintenance", "shutdown", "snapshot", "snapshot_validation",
         "schema_verification", "migration", "reconciliation", "sequence_verification",
         "configuration", "startup", "health", "critical_workflows", "decision")
REQUIRED_CHECKS = {
    "preflight": ("owner_authorization", "source_identity", "source_schema", "target_identity",
                  "postgres_version", "migration_ledger", "tls", "role_restrictions", "backup_verified",
                  "recovery_verified", "application_configuration", "file_storage", "cryptographic_continuity",
                  "representative_reconciliation", "pg94_acceptance", "pg96_acceptance"),
    "maintenance": ("traffic_blocked", "background_writers_blocked"),
    "shutdown": ("all_writers_stopped",),
    "snapshot": ("sqlite_backup_created", "paired_state_preserved"),
    "snapshot_validation": ("integrity", "source_identity", "recovery_pairing"),
    "schema_verification": ("ledger", "constraints", "indexes"),
    "migration": ("pg4", "pg5", "pg6", "pg7"),
    "reconciliation": ("rows", "payloads", "cryptographic_continuity", "discrepancies_disposed"),
    "sequence_verification": ("ownership", "next_values_safe"),
    "configuration": ("explicit_owner_approval", "verified_target", "write_boundary_recorded"),
    "startup": ("target_identity", "application_started"),
    "health": ("health", "pool_recovery"),
    "critical_workflows": ("authentication", "messaging", "files", "security"),
    "decision": ("owner_signoff", "write_state_recorded"),
}


def plan():
    return {"steps": [{"step": step, "required_checks": REQUIRED_CHECKS[step]} for step in STEPS],
            "production_authorized": False, "write_risk_begins_before": "startup"}


class CutoverError(RuntimeError):
    pass


def authorization_digest(record: dict) -> str:
    """Canonical digest of all owner-approved fields, excluding the digest itself."""
    body = dict(record)
    body["approval"] = dict(body.get("approval") or {})
    body["approval"].pop("binding_sha256", None)
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


def validate_authorization(record: dict, *, source_identity: dict, target_identity: dict,
                           evidence_root: Path, snapshot_sha256: str, plan_sha256: str,
                           claim_directory: Path, now: datetime | None = None) -> dict:
    """Check an owner-provisioned authorization record without executing cutover.

    This validates bindings and time limits only. The operator must independently
    authenticate the record and its evidence in protected storage.
    """
    now = now or datetime.now(timezone.utc)

    def timestamp(value):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
        except (AttributeError, TypeError, ValueError, OverflowError):
            return None

    def text(value):
        return isinstance(value, str) and bool(value.strip())

    source = source_identity if isinstance(source_identity, dict) else {}
    target = target_identity if isinstance(target_identity, dict) else {}
    issues = []
    digest_pattern = re.compile(r"[0-9a-f]{64}\Z")
    if not all(text(source.get(k)) for k in ("instance_id", "database_id")):
        issues.append("source_identity_incomplete")
    if (not all(text(target.get(k)) for k in ("database", "host", "system_identifier"))
            or not str(target.get("system_identifier", "")).isdecimal()
            or type(target.get("port")) is not int or not 1 <= target["port"] <= 65535):
        issues.append("target_identity_incomplete")
    if record.get("version") != 1 or record.get("source") != source or record.get("target") != target:
        issues.append("identity_mismatch")
    for name, actual in (("snapshot_sha256", snapshot_sha256), ("plan_sha256", plan_sha256)):
        if not isinstance(actual, str) or not digest_pattern.fullmatch(actual) or record.get(name) != actual:
            issues.append(name + "_mismatch")
    approval = record.get("approval") if isinstance(record.get("approval"), dict) else {}
    try:
        binding_ok = approval.get("binding_sha256") == authorization_digest(record)
    except (TypeError, ValueError):
        binding_ok = False
    if not binding_ok:
        issues.append("approval_binding_mismatch")
    try:
        identifier = record.get("authorization_id")
        if not isinstance(identifier, str) or str(uuid.UUID(identifier)) != identifier:
            raise ValueError
        directory = protected_directory(claim_directory)
        if (directory / (identifier + ".claimed")).exists():
            issues.append("authorization_already_claimed")
    except (OSError, ValueError, TypeError, RuntimeError):
        issues.append("protected_claim_registry_required")
    approved = timestamp(approval.get("approved_at_utc"))
    start, end = timestamp(record.get("window_start_utc")), timestamp(record.get("window_end_utc"))
    if (approval.get("decision") != "go" or not text(approval.get("owner"))
            or not text(approval.get("reference")) or not approved or approved > now
            or not start or not end or not start <= now < end or approved > end):
        issues.append("current_owner_go_approval_required")
    references = record.get("evidence") if isinstance(record.get("evidence"), dict) else {}
    try:
        evidence_root = protected_directory(evidence_root)
    except (OSError, ValueError, RuntimeError):
        issues.append("protected_evidence_directory_required")
    # Read only explicitly named sanitized receipts in the supplied evidence root.
    for kind in ("wp7", "pg94", "pg95", "pg96", "backup", "recovery", "rollback"):
        ref = references.get(kind) if isinstance(references.get(kind), dict) else {}
        digest = ref.get("sha256")
        if (not text(ref.get("reference")) or not isinstance(digest, str)
                or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest)
                or ref.get("verified") is not True or ref.get("source") != source or ref.get("target") != target):
            issues.append(kind + "_evidence_binding_required")
            continue
        try:
            name = ref.get("file")
            if not text(name) or Path(name).is_absolute() or ".." in Path(name).parts:
                raise ValueError
            path = protected_file(evidence_root / name)
            if not path.is_relative_to(evidence_root.absolute()) or path.stat().st_size > 1024 * 1024:
                raise ValueError
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError
            receipt = json.loads(raw.decode("utf-8-sig"))
            expected = {"wp7": "accepted", "pg94": "accepted", "pg95": "accepted", "pg96": "go", "backup": "verified",
                        "recovery": "verified", "rollback": "approved"}[kind]
            if (not isinstance(receipt, dict) or receipt.get("kind") != kind or receipt.get("status") != expected
                    or receipt.get("reference") != ref["reference"] or receipt.get("source") != source
                    or receipt.get("target") != target):
                raise ValueError
        except (OSError, ValueError, TypeError, RuntimeError):
            issues.append(kind + "_evidence_invalid")
    return {"status": "blocked" if issues else "authorization_record_validated",
            "issues": issues, "production_execution_authorized": False}


def claim_authorization(record: dict, **validation) -> dict:
    """Consume a validated authorization once. This never executes cutover."""
    result = validate_authorization(record, **validation)
    if result["status"] != "authorization_record_validated":
        return result
    directory = protected_directory(validation["claim_directory"])
    path = directory / (record["authorization_id"] + ".claimed")
    try:
        with path.open("x", encoding="utf-8") as stream:
            json.dump({"binding_sha256": authorization_digest(record),
                       "claimed_at_utc": datetime.now(timezone.utc).isoformat()}, stream)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError:
        return {"status": "blocked", "issues": ["authorization_already_claimed"],
                "production_execution_authorized": False}
    return {"status": "claimed", "issues": [], "production_execution_authorized": False}


@dataclass(frozen=True)
class Receipt:
    step: str
    target: str
    evidence: Path
    expected_sha256: str
    approval_reference: str


def evaluate(target: str, receipts: list[Receipt]) -> dict:
    """Validate ordered operator evidence. Receipts do not authorize execution."""
    if not target or not target.strip():
        raise CutoverError("An explicit target identity is required")
    verified = []
    for receipt in receipts:
        if len(verified) >= len(STEPS) or receipt.step != STEPS[len(verified)]:
            raise CutoverError("Missing, repeated or out-of-order step")
        if receipt.target != target or not receipt.approval_reference.strip():
            raise CutoverError("Target or operator evidence reference mismatch")
        if sha256(checked_path(receipt.evidence)) != receipt.expected_sha256:
            raise CutoverError("Evidence checksum mismatch")
        try:
            evidence = json.loads(receipt.evidence.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            raise CutoverError("Invalid evidence record") from None
        if evidence.get("status") != "passed" or evidence.get("target") != target or evidence.get("step") != receipt.step:
            raise CutoverError("Evidence does not establish the requested step")
        checks = evidence.get("checks", {})
        if not isinstance(checks, dict) or not all(checks.get(k) is True for k in REQUIRED_CHECKS[receipt.step]):
            raise CutoverError("Required step checks are missing")
        verified.append(receipt.step)
    return {"status": "evidence_complete" if len(verified) == len(STEPS) else "pending",
            "verified_steps": verified, "next_step": STEPS[len(verified)] if len(verified) < len(STEPS) else None,
            "production_authorized": False,
            # Startup may have been attempted even when its receipt is missing.
            "writes_may_have_started": True if "configuration" in verified else None}


def rollback_decision(*, traffic_state: str, sqlite_snapshot_verified: bool,
                      paired_state_verified: bool, applications_quiesced: bool) -> dict:
    """Unknown write state is treated as potentially containing PostgreSQL writes."""
    if traffic_state not in {"never_started", "writes_possible", "writes_confirmed", "unknown"}:
        raise CutoverError("Invalid traffic state")
    if (traffic_state == "never_started" and sqlite_snapshot_verified and paired_state_verified
            and applications_quiesced):
        action = "eligible_for_owner_approved_sqlite_restore"
    else:
        action = "quiesce_and_reconcile_before_recovery"
    return {"action": action, "automatic_switch": False, "preserve_both_databases": True}
