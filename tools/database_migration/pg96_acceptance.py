"""Offline PG-9 evidence consolidation. No database or service access.

The manifest is an owner-controlled attestation, not a digital signature.
Legacy reports lack cluster IDs. Their scope and cluster binding must be
independently established by the owner before the manifest is approved.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import re
from pathlib import Path

from tools.database_backup.storage import checked_path
from .pg94_evidence_binding import review_digest


PHASES = tuple(f"PG-9.{n}" for n in range(1, 6)) + ("OA6",)
TIME_FIELDS = {"PG-9.1": "generated_at_utc", "PG-9.2": "generated_at",
               "PG-9.3": "generated_at", "PG-9.4": "generated_at_utc",
               "PG-9.5": "timestamp_utc", "OA6": "generated_utc"}
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
GIT_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
STAGING_DATABASE = re.compile(r"xaciona_pg[a-z0-9_]*_test\Z")


def _object(value):
    return value if isinstance(value, dict) else {}


def _time(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except (AttributeError, ValueError, TypeError, OverflowError):
        return None


def _present(value):
    return isinstance(value, str) and bool(value.strip())


def _pg95_provenance_valid(report):
    provenance = _object(report.get("provenance"))
    commit = provenance.get("git_commit")
    database = provenance.get("database")
    version = provenance.get("postgresql_version")
    system_id = provenance.get("system_identifier")
    return (isinstance(commit, str) and bool(GIT_COMMIT.fullmatch(commit)) and bool(commit.strip("0"))
            and provenance.get("working_tree_clean") is True
            and isinstance(database, str) and bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*_test", database))
            and isinstance(version, str) and bool(re.fullmatch(r"18(?:\.\d+)?(?: [^\r\n]+)?", version))
            and isinstance(system_id, str) and bool(re.fullmatch(r"[1-9][0-9]*", system_id)))


def _identity_valid(phase, identity, target):
    if not isinstance(identity, dict) or not _present(identity.get("database")):
        return False
    cluster = identity.get("system_identifier")
    if not isinstance(cluster, str) or not cluster.isdecimal():
        return False
    if phase in {"PG-9.2", "PG-9.3", "PG-9.5"}:
        return (identity.get("environment") == "disposable" and identity["database"] != target.get("database")
                and identity["database"].endswith("_test")
                and (phase == "PG-9.5" or (identity.get("source_database") == target.get("database")
                     and identity.get("source_system_identifier") == target.get("system_identifier"))))
    return (identity.get("environment") == "staging" and identity.get("database") == target.get("database")
            and cluster == target.get("system_identifier"))


def _read_report(root: Path, entry: dict):
    name, digest = entry.get("file"), entry.get("sha256")
    if not _present(name) or not isinstance(digest, str) or not SHA256.fullmatch(digest):
        raise ValueError("invalid_reference")
    relative = Path(name)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("unsafe_reference")
    path = checked_path(root / relative)
    if not path.is_relative_to(root.absolute()):
        raise ValueError("unsafe_reference")
    if not path.is_file() or path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("report_unavailable")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("checksum_mismatch")
    report = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(report, dict):
        raise ValueError("invalid_report")
    return report


def _checks(phase, report, database):
    """Validate the actual producer formats in addition to their summary status."""
    target = _object(report.get("target"))
    if phase == "OA6":
        stages = _object(report.get("stage_status"))
        signoff = _object(report.get("operator_signoff"))
        approved_at = _time(signoff.get("approved_at_utc"))
        generated_at = _time(report.get("generated_utc"))
        validation = _object(report.get("evidence_validation"))
        index = report.get("evidence_index")
        indexed = {item.get("stage"): item.get("sha256") for item in index if isinstance(item, dict)} if isinstance(index, list) else {}
        oa1 = [{k: v for k, v in item.items() if k != "stage"} for item in index
               if isinstance(item, dict) and item.get("stage") == "OA1"] if isinstance(index, list) else []
        stages_hashes = {f"OA{n}": indexed.get(f"OA{n}") for n in range(2, 6)}
        index_ok = (isinstance(index, list) and len(index) == len(oa1) + 4 and len(oa1) >= 2
                    and all(isinstance(item.get("sha256"), str) and SHA256.fullmatch(item["sha256"]) for item in oa1)
                    and all(sum(isinstance(item, dict) and item.get("stage") == stage for item in index) == 1
                            for stage in stages_hashes))
        return (report.get("stage") == "OA6" and report.get("overall_status") == "PASSED"
                and all(_object(stages.get(f"OA{n}")).get("status") in
                        {"PASSED", "PASSED_WITH_APPROVED_EXCEPTIONS"} for n in range(1, 6))
                and signoff.get("approval_granted") is True
                and isinstance(report.get("review_sha256"), str) and SHA256.fullmatch(report["review_sha256"])
                and signoff.get("reviewed_evidence_sha256") == report["review_sha256"]
                and index_ok and report["review_sha256"] == review_digest(target, oa1, stages_hashes)
                and report.get("cutover_authorized") is False and validation.get("upstream_hashes_match") is True
                and type(validation.get("max_age_seconds")) is int and validation["max_age_seconds"] > 0
                and all(isinstance(indexed.get(f"OA{n}"), str) and SHA256.fullmatch(indexed[f"OA{n}"])
                        for n in range(2, 6))
                and signoff.get("status") == "APPROVED_BY_OPERATOR" and _present(signoff.get("operator"))
                and approved_at is not None and generated_at is not None and approved_at <= generated_at)
    if report.get("phase") != phase:
        return False
    if phase == "PG-9.1":
        checks = _object(report.get("checks"))
        pg = _object(checks.get("postgresql_staging"))
        schema = _object(pg.get("schema_inventory"))
        ledger = _object(pg.get("migration_ledger"))
        return (report.get("status") == "passed" and not report.get("blockers")
                and not report.get("operational_findings") and report.get("target_database_requested") == database
                and _object(checks.get("historical_pg4_to_pg8_evidence")).get("status") == "passed"
                and pg.get("status") == "passed" and pg.get("transaction_read_only") is True
                and _object(pg.get("target")).get("database") == database
                and ledger.get("status") == "passed"
                and all(schema.get(k) == [] for k in ("missing_tables", "missing_columns", "missing_indexes"))
                and _object(pg.get("foreign_keys")).get("unvalidated_constraint_count") == 0
                and _object(pg.get("administrator_account_permissions")).get("status") == "passed")
    if phase == "PG-9.2":
        regression = _object(report.get("regression_tests"))
        return (report.get("status") == "passed" and report.get("source_staging_database") == database
                and target.get("classification") == "disposable_local_test_clone"
                and report.get("known_runtime_gaps") == [] and regression.get("exit_code") == 0
                and regression.get("failures") == 0 and regression.get("errors") == 0
                and _object(report.get("cleanup")).get("disposable_database_removed") is True)
    if phase == "PG-9.3":
        restore = _object(report.get("database_restore"))
        return (report.get("status") == "passed" and report.get("source_database") == database
                and target.get("classification") == "isolated_disposable_restore"
                and restore.get("status") == "passed" and restore.get("schema_migrations_up_to_date") is True
                and restore.get("migration_ledger_matches_source") is True
                and restore.get("table_count_differences") == {}
                and restore.get("audit_chain_status") == "verified"
                and restore.get("cryptographic_key_markers_verified") is True
                and _object(report.get("durable_data_copy")).get("matches") is True
                and _object(report.get("file_payload_references")).get("exclusion_identity_independently_verified") is True
                and _object(report.get("file_payload_references")).get("unclassified_missing_payload_count") == 0
                and _object(report.get("controlled_restart_recovery_drill")).get("status") == "passed")
    if phase == "PG-9.4":
        phases = _object(report.get("phases"))
        return (report.get("status") == "accepted" and target.get("database") == database
                and target.get("environment") == "staging"
                and all(_object(phases.get(f"PG-9.4.{n}")).get("passed") is True for n in range(1, 7)))
    if phase == "PG-9.5":
        workload = _object(report.get("workload"))
        operations = _object(workload.get("operations"))
        required = {"login", "logout", "sessions", "account", "direct_delivery", "group_fanout",
                    "upload_complete", "download", "poll_create", "poll_vote", "security_verify", "reconnect"}
        return (report.get("status") == "passed" and report.get("production_acceptance") is False
                and workload.get("status") == "passed"
                and isinstance(workload.get("total_operations"), int) and workload["total_operations"] > 0
                and workload.get("failed_operations") == 0 and workload.get("socket_errors") == 0
                and workload.get("worker_failures") == [] and workload.get("file_verified") is True
                and all(type(_object(operations.get(k)).get("count")) is int
                        and operations[k]["count"] > 0 and _object(operations[k]).get("errors") == 0 for k in required)
                and _object(report.get("pool_saturation")).get("recovered") is True
                and _object(report.get("transactions")).get("rollback_verified") is True
                and _object(report.get("transactions")).get("lock_timeout_observed") is True
                and _object(report.get("transactions")).get("tls_verified") is True
                and report.get("database_reconnection") is True and report.get("application_restart") is True
                and _object(report.get("audit")).get("status") == "verified"
                and report.get("audit_after_reconnection") == "verified")
    return False


def assess(manifest: dict, root: Path, *, now: datetime | None = None, consolidate: bool = False) -> dict:
    """Assess explicit evidence. Consolidation is gated on all prerequisites."""
    now = now or datetime.now(timezone.utc)
    target = _object(manifest.get("target"))
    database, cluster = target.get("database"), target.get("system_identifier")
    issues, verified = [], {}
    if (manifest.get("version") != 1 or not isinstance(database, str) or not STAGING_DATABASE.fullmatch(database)
            or not isinstance(cluster, str)
            or not cluster.isdecimal() or target.get("environment") != "staging"):
        issues.append("invalid_target_identity")
    entries = _object(manifest.get("evidence"))
    for phase in PHASES:
        entry = _object(entries.get(phase))
        approval = _object(entry.get("approval"))
        identity = entry.get("identity")
        approved = _time(approval.get("approved_at_utc"))
        if (approval.get("approved") is not True or not _present(approval.get("owner"))
                or not _present(approval.get("reference")) or not approved or approved > now
                or approval.get("sha256") != entry.get("sha256")
                or not _identity_valid(phase, identity, target) or approval.get("evidence_identity") != identity
                or approval.get("target") != target
                or approval.get("scope") != ("disposable_technical" if phase == "PG-9.5" else "staging_acceptance")):
            issues.append(phase + ":owner_binding_missing_or_invalid")
            continue
        if phase == "PG-9.5" and (approval.get("operational_acceptance") is not True
                or approval.get("minimum_soak_seconds") != entry.get("minimum_soak_seconds")):
            issues.append(phase + ":operational_acceptance_missing")
            continue
        try:
            report = _read_report(root, entry)
        except (OSError, ValueError, UnicodeError, TypeError, RuntimeError):
            issues.append(phase + ":artifact_missing_unsafe_or_changed")
            continue
        stamp = _time(report.get(TIME_FIELDS[phase]))
        age = entry.get("max_age_seconds")
        native_target = _object(report.get("target"))
        if phase == "PG-9.5" and not _pg95_provenance_valid(report):
            issues.append(phase + ":provenance_missing_invalid_or_dirty")
        elif (phase in {"PG-9.2", "PG-9.3"} and native_target.get("database") != identity["database"]
                or phase == "PG-9.5" and native_target.get("database") is not None
                and native_target["database"] != identity["database"]
                or phase == "PG-9.5" and (report["provenance"]["database"] != identity["database"]
                    or report["provenance"]["system_identifier"] != identity["system_identifier"])
                or native_target.get("system_identifier") is not None
                and native_target["system_identifier"] != identity["system_identifier"]):
            issues.append(phase + ":native_identity_mismatch")
        elif (not stamp or type(age) is not int or age <= 0 or stamp > now or approved < stamp
                or (now - stamp).total_seconds() > age):
            issues.append(phase + ":timestamp_invalid_or_stale")
        elif phase == "PG-9.5" and not _soak_satisfied(report, entry):
            issues.append(phase + ":approved_soak_requirement_not_met")
        elif phase == "PG-9.2" and _object(report.get("evidence")).get("pg91_report") != Path(
                str(_object(entries.get("PG-9.1")).get("file", ""))).name:
            issues.append(phase + ":pg91_reference_mismatch")
        elif phase == "OA6" and approval.get("pg94_sha256") != _object(entries.get("PG-9.4")).get("sha256"):
            issues.append(phase + ":pg94_binding_mismatch")
        elif phase == "OA6" and (_object(report.get("target")).get("database") != database
                or _object(report.get("target")).get("system_identifier") != cluster):
            issues.append(phase + ":target_mismatch")
        elif not _checks(phase, report, database):
            issues.append(phase + ":evidence_checks_failed")
        else:
            verified[phase] = {"sha256": entry["sha256"], "generated_at_utc": stamp.isoformat(),
                               "identity": {k: identity[k] for k in ("database", "system_identifier", "environment")}}
    ready = not issues
    return {"phase": "PG-9.6", "status": ("go" if consolidate else "ready_for_consolidation") if ready else "blocked",
            "target": {"database": database, "system_identifier": cluster, "environment": "staging"} if ready else None,
            "verified": verified, "blockers": issues, "production_cutover_authorized": False,
            "scope": "offline_evidence_consolidation"}


def _soak_satisfied(report, entry):
    """Use the owner's approved duration; no implicit performance threshold."""
    minimum = entry.get("minimum_soak_seconds")
    workload = _object(report.get("workload"))
    elapsed = workload.get("load_seconds")
    samples = _object(report.get("resource_samples")).get("samples")
    return (type(minimum) in (int, float) and math.isfinite(minimum) and minimum > 0
            and type(elapsed) in (int, float) and math.isfinite(elapsed) and elapsed >= minimum
            and type(samples) is int and samples > 0)
