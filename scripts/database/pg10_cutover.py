"""Evaluate cutover receipts or a rollback decision without changing services."""
import argparse
import json
from pathlib import Path

from tools.database_backup.storage import protected_file, sha256
from tools.database_migration.pg10_cutover import (Receipt, claim_authorization, evaluate, plan,
    rollback_decision, validate_authorization)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("plan")
    check = sub.add_parser("evaluate")
    check.add_argument("--receipts", type=Path, required=True)
    for command in ("authorization-check", "authorization-claim"):
        authorization = sub.add_parser(command, help="Validate or consume an owner record without executing cutover")
        for option in ("record", "identities", "evidence-root", "snapshot", "plan", "claim-directory"):
            authorization.add_argument("--" + option, type=Path, required=True)
    rollback = sub.add_parser("rollback")
    rollback.add_argument("--traffic-state", choices=("never_started", "writes_possible", "writes_confirmed", "unknown"), required=True)
    for flag in ("sqlite-snapshot-verified", "paired-state-verified", "applications-quiesced"):
        rollback.add_argument("--" + flag, action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "plan":
            result = plan()
        elif args.command in {"authorization-check", "authorization-claim"}:
            record = json.loads(protected_file(args.record).read_text(encoding="utf-8-sig"))
            identities = json.loads(protected_file(args.identities).read_text(encoding="utf-8-sig"))
            operation = claim_authorization if args.command == "authorization-claim" else validate_authorization
            result = operation(record, source_identity=identities.get("source"), target_identity=identities.get("target"),
                evidence_root=args.evidence_root, snapshot_sha256=sha256(protected_file(args.snapshot)),
                plan_sha256=sha256(args.plan),
                claim_directory=args.claim_directory)
        elif args.command == "evaluate":
            data = json.loads(args.receipts.read_text(encoding="utf-8"))
            receipts = [Receipt(r["step"], r["target"], Path(r["evidence"]), r["sha256"], r["approval_reference"])
                        for r in data["receipts"]]
            result = evaluate(data["target"], receipts)
        else:
            result = rollback_decision(traffic_state=args.traffic_state,
                sqlite_snapshot_verified=args.sqlite_snapshot_verified, paired_state_verified=args.paired_state_verified,
                applications_quiesced=args.applications_quiesced)
    except Exception as exc:
        result = {"status": "blocked", "error_type": type(exc).__name__}
    print(json.dumps(result, sort_keys=True))
    return 1 if result.get("status") == "blocked" else 0


if __name__ == "__main__":
    raise SystemExit(main())
