"""Run the protected local representative-data handoff. No production cutover."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from tools.database_migration import pg10_representative_handoff as handoff
from tools.database_migration.pg10_representative_intake import IntakeError


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "execute", "_worker", "_runtime"))
    for name in ("protected-root", "authorization", "capture", "run"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "_runtime":
            result = handoff.runtime_checks(args.authorization, args.protected_root, args.run)
        else:
            operation = {"prepare": handoff.prepare, "execute": handoff.execute, "_worker": handoff.worker}[args.command]
            result = operation(args.authorization, args.protected_root, args.capture, args.run)
    except IntakeError as exc:
        result = {"status": "blocked", "reason": str(exc)}
    except Exception:
        result = {"status": "blocked", "reason": "operation_failed"}
    print(json.dumps(result, sort_keys=True))
    return 0 if result.get("status") in {"prepared", "passed"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
