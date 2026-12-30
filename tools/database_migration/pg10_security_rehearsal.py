"""Execute the existing PG-7 phases against the verified WP-5 private cluster."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from tools.database_migration.pg7_bulk_common import write_json

ROOT = Path(__file__).resolve().parents[2]


def _acl_evidence(output: Path, source_data: Path, source: Path, password: str) -> dict:
    from tools.database_migration.pg7_synthetic_windows import assess, protect_new_credential
    credential = output / "synthetic-migrator.credential"
    paths = {name: str(source_data / filename) for name, filename in (
        ("audit", "audit.key"), ("rate_limit", "rate_limit.key"), ("totp", "totp.key"))}
    paths.update(data_directory=str(source_data), sqlite_database=str(source), xaciona_root=str(output),
                 secrets_directory=str(source_data), migrator_credential=str(credential), report_directory=str(output))
    protect_new_credential(credential, password)
    evidence = assess({name: Path(path) for name, path in paths.items()})
    return {name: {**item, "status": "secure" if not item["reparse_point"]
                   and item["unexpected_allow_count"] == 0 else "insecure"}
            for name, item in evidence.items()}


def _runtime(phase: str, output: Path, database: str, target_data: Path,
             app_password: str, migrator_password: str) -> None:
    env = dict(os.environ, XACIONA_DB_USER="xaciona_app", XACIONA_DB_PASSWORD=app_password,
               XACIONA_PG_MIGRATOR_PASSWORD=migrator_password, XACIONACHAT_DATA=str(target_data))
    subprocess.run([sys.executable, str(ROOT / "scripts/database/pg7_runtime_probe.py"),
                    phase, str(output), database, str(target_data)], cwd=ROOT, env=env,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    report = output / (phase + ".json")
    if not report.is_file() or json.loads(report.read_text(encoding="utf-8")).get("status") != "passed":
        raise RuntimeError("PG-7 runtime acceptance blocked")


def _representative_acl(output: Path, source: Path, source_data: Path, protected_root: Path,
                        migrator_credential: Path | None) -> dict:
    from tools.database_migration import pg10_representative_intake as intake
    from tools.database_migration.pg7_synthetic_windows import assess

    if migrator_credential is None:
        raise ValueError("Protected migrator credential reference required")
    intake._protect(migrator_credential, protected_root)
    paths = {name: source_data / filename for name, filename in (
        ("audit", "audit.key"), ("rate_limit", "rate_limit.key"), ("totp", "totp.key"))}
    paths.update(data_directory=source_data, sqlite_database=source, xaciona_root=output,
                 secrets_directory=source_data, migrator_credential=migrator_credential,
                 report_directory=output)
    return {name: {**item, "status": "secure" if not item["reparse_point"]
                   and item["unexpected_allow_count"] == 0 else "insecure"}
            for name, item in assess(paths, allow_sandbox_read=False).items()}


def run_security(*, output: Path, source: Path, source_data: Path, target_data: Path,
                 database: str, port: int, cert: Path, app_password: str, migrator_password: str,
                 representative_authorization: Path | None = None, protected_root: Path | None = None,
                 migrator_credential: Path | None = None) -> None:
    from tools.database_migration.pg7_preflight import run_pg71_preflight
    from tools.database_migration.pg7_key_bootstrap import run_pg72
    from tools.database_migration.pg7_key_provision import run_provisioning
    from tools.database_migration.pg7_rate_limit import run_pg73_migration
    from tools.database_migration.pg7_recovery import run_pg74
    from tools.database_migration.pg7_audit import run_pg75
    from tools.database_migration.pg7_hardening import run_pg76

    if representative_authorization is None:
        if (os.environ.get("XACIONA_PG7_DISPOSABLE_PORT") != str(port)
                or os.environ.get("XACIONA_DB_NAME") != database
                or not output.resolve().is_relative_to(ROOT / "artifacts")):
            raise ValueError("Verified disposable WP-5 target required")
    else:
        from tools.database_migration import pg10_representative_intake as intake
        if protected_root is None:
            raise ValueError("Protected representative workspace required")
        auth = intake.load_authorization(representative_authorization, protected_root, "execute_migration")
        target = auth.get("target", {})
        approved_cert = intake._inside(protected_root, target.get("ca_certificate"))
        if ("stage_original_keys" not in auth["allowed_actions"] or not auth.get("key_access_reference")
                or target.get("database") != database or target.get("port") != port
                or os.environ.get("XACIONA_DB_NAME") != database
                or os.environ.get("XACIONA_DB_HOST") != "127.0.0.1"
                or os.environ.get("XACIONA_DB_PORT") != str(port)
                or os.environ.get("XACIONA_DB_SSL_MODE") != "verify-full"
                or os.environ.get("XACIONA_DB_SSL_ROOT_CERT") != str(approved_cert)
                or cert != approved_cert
                or source_data != output / "migration-data" or source != source_data / "officechat.db"
                or target_data != output / "target-data"):
            raise ValueError("Approved representative key staging required")
        for path, directory in ((output, True), (source, False), (source_data, True), (target_data, True)):
            intake._protect(path, protected_root, directory=directory)
        for name in ("audit.key", "rate_limit.key", "totp.key"):
            intake._protect(source_data / name, protected_root)
        with intake._readonly_target(auth, protected_root):
            pass
    p = lambda name: output / (name + ".json")

    def require(report: dict, accepted: tuple[str, ...] = ("passed",)) -> None:
        if report.get("status") not in accepted:
            raise RuntimeError("PG-7 phase blocked")

    os.environ["XACIONACHAT_DATA"] = str(source_data)
    # Fresh private directory only. The existing PG-7.2 provisioner requires
    # these startup guards before it will copy any key material.
    from tools.database_migration.pg7_key_provision import _write_new_file_atomic
    _write_new_file_atomic(target_data / ".xaciona-pg7-staging", json.dumps({
        "format_version": 1, "managed_by": "PG-7.2-key-provisioning",
        "target_database": database, "audit_chain_state": "pending_pg7_5",
    }, sort_keys=True).encode("utf-8"))
    _write_new_file_atomic(target_data / ".xaciona-pg7-audit-chain-import-pending",
                           f"target_database={database}\nrequired_phase=PG-7.5\n".encode("utf-8"))
    if representative_authorization is None:
        acl = _acl_evidence(output, source_data, source, migrator_password)
    else:
        acl = _representative_acl(output, source, source_data, protected_root, migrator_credential)
    result = run_pg71_preflight(sqlite_path=source, data_directory=source_data,
        pg6_data_report=p("pg6-verify"), pg6_runtime_report=p("pg67-runtime"),
        key_acl=acl, staging_data_directory=target_data)
    write_json(p("pg71"), result)
    require(result, ("ready_for_pg7_2", "ready_for_pg7_2_with_warnings"))
    for mode in ("dry_run", "apply", "verify_only"):
        name = "pg72-" + mode
        result = run_pg72(sqlite_path=source, data_directory=source_data, pg71_report=p("pg71"),
                          mode=mode, apply_report=p("pg72-apply") if mode == "verify_only" else None)
        write_json(p(name), result)
        require(result, ("ready_for_apply",) if mode == "dry_run" else ("passed",))
    for mode in ("dry_run", "apply", "verify_only"):
        name = "pg72-keys-" + mode
        result = run_provisioning(sqlite_path=source, source_data_dir=source_data, staging_data_dir=target_data,
            pg71_report=p("pg71"), pg72_apply_report=p("pg72-apply"), target_db=database, mode=mode)
        write_json(p(name), result)
        require(result, ("ready_for_apply",) if mode == "dry_run" else ("passed",))

    os.environ["XACIONACHAT_DATA"] = str(target_data)
    common = dict(sqlite_path=source, target_database=database, pg71_report=p("pg71"),
                  pg72_marker_apply_report=p("pg72-apply"), pg72_key_apply_report=p("pg72-keys-apply"),
                  pg72_key_verify_report=p("pg72-keys-verify_only"))
    for mode in ("dry_run", "apply", "verify_only"):
        result = run_pg73_migration(**common, source_data_dir=source_data, staging_data_dir=target_data,
            mode=mode, dry_run_report=p("pg73-dry_run") if mode == "apply" else None,
            state_migration_report=p("pg73-apply") if mode == "verify_only" else None,
            report_path=p("pg73-" + mode))
        require(result, ("ready_for_apply",) if mode == "dry_run" else ("passed",))
    # The separate PG-7.3 retention reconciliation utility is only for
    # previously accepted, expired target-only buckets. This fresh migration
    # requires exact equality and must not perform retention deletion.
    if not all(item.get("matches") is True for item in result["reconciliation"].values()):
        raise RuntimeError("PG-7.3 strict reconciliation failed")
    for mode in ("dry_run", "apply", "verify_only"):
        result = run_pg74(**common, pg73_verify_report=p("pg73-verify_only"), mode=mode,
            dry_run_report=p("pg74-dry_run") if mode == "apply" else None,
            state_migration_report=p("pg74-apply") if mode == "verify_only" else None,
            report_path=p("pg74-" + mode))
        require(result, ("ready_for_apply",) if mode == "dry_run" else ("passed",))
    for mode in ("dry_run", "apply", "verify_only"):
        result = run_pg75(**common, source_data_dir=source_data, staging_data_dir=target_data,
            pg73_verify_report=p("pg73-verify_only"), pg74_verify_report=p("pg74-verify_only"),
            mode=mode, dry_run_report=p("pg75-dry_run") if mode == "apply" else None,
            state_migration_report=p("pg75-apply") if mode == "verify_only" else None,
            release_startup=mode == "verify_only", report_path=p("pg75-" + mode))
        require(result, ("ready_for_apply",) if mode == "dry_run" else ("passed",))
    for mode in ("dry_run", "apply", "verify_only"):
        result = run_pg76(target_database=database, staging_data_dir=target_data,
            pg73_apply_report=p("pg73-apply"), pg73_verify_report=p("pg73-verify_only"),
            pg74_apply_report=p("pg74-apply"), pg74_verify_report=p("pg74-verify_only"),
            pg75_apply_report=p("pg75-apply"), pg75_verify_report=p("pg75-verify_only"),
            mode=mode, dry_run_report=p("pg76-dry_run") if mode == "apply" else None,
            state_migration_report=p("pg76-apply") if mode == "verify_only" else None,
            report_path=p("pg76-" + mode))
        require(result, ("ready_for_apply",) if mode == "dry_run" else ("passed",))
