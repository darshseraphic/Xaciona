"""Preflight or consolidate explicitly supplied PG-9 evidence without DB access."""
import argparse
import json
from pathlib import Path

from tools.database_migration.pg96_acceptance import assess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("preflight", "consolidate"))
    parser.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.manifest.stat().st_size > 1024 * 1024:
            raise ValueError("manifest too large")
        manifest = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
        if not isinstance(manifest, dict):
            raise ValueError("invalid manifest")
        result = assess(manifest, args.manifest.absolute().parent, consolidate=args.command == "consolidate")
    except (OSError, ValueError, TypeError):
        result = {"phase": "PG-9.6", "status": "blocked", "blockers": ["invalid_manifest"],
                  "production_cutover_authorized": False}
    print(json.dumps(result, indent=2, sort_keys=True))
    return 1 if result["status"] == "blocked" else 0


if __name__ == "__main__":
    raise SystemExit(main())
