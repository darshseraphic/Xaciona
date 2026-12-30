"""Measure local regression prerequisites without accessing application data."""
import argparse
import json
import os
import tempfile
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = {}
    with tempfile.TemporaryDirectory(dir=args.output.parent) as directory:
        source = Path(directory) / "source.txt"
        target = Path(directory) / "link.txt"
        source.write_text("synthetic", encoding="utf-8")
        result["regular_file_write"] = source.read_text(encoding="utf-8") == "synthetic"
        try:
            os.link(source, target)
            result["hard_link"] = {"success": target.read_text(encoding="utf-8") == "synthetic"}
        except OSError as exc:
            result["hard_link"] = {"success": False, "type": type(exc).__name__, "winerror": getattr(exc, "winerror", None), "errno": exc.errno}
    try:
        import psutil
        psutil.swap_memory()
        result["swap_memory"] = {"success": True}
    except (ImportError, OSError, RuntimeError) as exc:
        result["swap_memory"] = {"success": False, "type": type(exc).__name__, "message": str(exc)}
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
