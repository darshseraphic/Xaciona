"""Render a PG-10 inventory from sanitized snapshot and target preflight reports."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.database_migration.pg10_rehearsal import KEYS, SPECS
from tools.database_migration import pg4_account_state, pg5_preflight, pg6_files_polls, pg7_preflight


def render(source: dict, target: dict) -> str:
    phase = {"users": "PG-4.2"}
    for name, specs in (("PG-4.3–4.6", pg4_account_state.TABLE_SPECS),
                        ("PG-5", pg5_preflight.TABLE_SPECS), ("PG-6", pg6_files_polls.TABLE_SPECS)):
        phase.update({s.name: name for s in specs})
    phase.update({name: "PG-7" for name in pg7_preflight.SECURITY_TABLES})
    phase["server_settings"] = "PG-7 scoped keys / PG-10 storage limit"
    lines = ["# PG-10 migration engine inventory", "",
             "This inventory combines the initialized synthetic SQLite schema, the live disposable PostgreSQL catalog and the phase implementations. Production schema drift remains to be checked against an authorized copy.", "",
             "All mapped columns are listed below. The phase tools preserve identifiers and timestamps. PG-4 excludes expired sessions and login challenges at the recorded cutoff. PG-5 inserts message references in dependency order. PG-6 streams file payloads separately. PG-7 requires the original key material and its verification reports. The PG-10 setting copy never overwrites a conflicting value.", ""]
    tables = source["inventory"]["tables"]
    for table, meta in sorted(tables.items()):
        lines.extend([f"## {table}", ""])
        if table not in SPECS:
            lines.extend([("- SQLite history is not copied. PostgreSQL maintains its own forward-only ledger, verified against its registry."
                           if table == "xaciona_schema_migrations" else "- Unclassified source table. Migration acceptance is blocked."), ""])
            continue
        columns = SPECS[table]
        fks = [f"{fk['from']} → {fk['table']}.{fk['to']}" for fk in meta["foreign_keys"]]
        unique = [i["name"] for i in meta["indexes"] if i["unique"]]
        constraints = [c for c in target["constraints"] if c["table_name"] == table]
        indexes = [i for i in target["indexes"] if i["table_name"] == table]
        pg_fks = [c["definition"] for c in constraints if c["type"] == "f"]
        pg_unique = [c["name"] for c in constraints if c["type"] in ("p", "u")] + [i["name"] for i in indexes if i["is_unique"]]
        binary = [c["name"] for c in meta["columns"] if "BLOB" in c["type"].upper()]
        crypto = ("Preserve password hashes and TOTP ciphertext; verify with the original TOTP key." if table in ("users", "join_requests") else
                  "Preserve token hashes; never export raw tokens." if table in ("sessions", "login_challenges", "security_verification_grants", "totp_recovery_codes") else
                  "Verify key markers and audit-chain continuity with the original audit key." if table.startswith("security_audit") or table == "security_state" else
                  "Verify rate-limit key continuity and scoped markers." if table in ("rate_limit_buckets", "server_settings") else "No additional cryptographic transformation identified.")
        verify = ("PG-4 source/target digests and account checks" if phase[table].startswith("PG-4") else
                  "PG-5 digests, foreign-key and runtime checks" if phase[table] == "PG-5" else
                  "PG-6 metadata, payload hashes and runtime checks" if phase[table] == "PG-6" else
                  "PG-7 security verification and PG-10 strict comparison" if phase[table] == "PG-7" else "PG-10 conflict-safe copy and strict comparison")
        lines.extend([f"- Source `SQLite.{table}` → destination `xaciona.{table}` using {phase[table]}.",
                      f"- Columns and transformation input `{'`, `'.join(columns)}`.",
                      f"- Source primary key `{'`, `'.join(meta['primary_key']) or '(none)'}`. Migration ordering/key `{'`, `'.join(KEYS[table])}`. Identifiers are preserved.",
                      f"- Source foreign keys {'; '.join(fks) or 'none'}. Destination {'; '.join(pg_fks) or 'none'}.",
                      f"- Source unique indexes {', '.join(unique) or 'none'}. Destination unique/primary indexes {', '.join(dict.fromkeys(pg_unique)) or 'none'}.",
                      f"- Destination indexes {', '.join(i['name'] for i in indexes) or 'none'}. Check definitions against the catalog report before cutover.",
                      f"- Binary columns {', '.join(binary) or 'none'}. " + ("File payloads reside in separate storage and require PG-6 verification." if table in ("files", "uploads") else "Binary columns are copied as bytes."),
                      f"- {crypto}", f"- Verification {verify}, plus PG-10 strict row comparison.",
                      "- Acceptance remains conditional on representative data and operator-approved evidence."
                      + (" Unmapped columns require review." if meta["unmapped_columns"] else ""), ""])
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-report", type=Path, required=True)
    parser.add_argument("--target-report", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    document = render(json.loads(args.source_report.read_text(encoding="utf-8")),
                      json.loads(args.target_report.read_text(encoding="utf-8")))
    with args.output.open("x", encoding="utf-8") as stream:
        stream.write(document)


if __name__ == "__main__":
    main()
