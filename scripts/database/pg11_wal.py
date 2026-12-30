"""PostgreSQL archive_command / restore_command helper."""
import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tools.database_backup.wal import archive_file, fetch_file


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    archive = sub.add_parser("archive")
    archive.add_argument("--root", type=Path, required=True)
    archive.add_argument("--source", type=Path, required=True)
    archive.add_argument("--name", required=True)
    fetch = sub.add_parser("fetch")
    fetch.add_argument("--root", type=Path, required=True)
    fetch.add_argument("--data-directory", type=Path, required=True)
    fetch.add_argument("--target", type=Path, required=True)
    fetch.add_argument("--name", required=True)
    args = parser.parse_args()
    try:
        if args.action == "archive":
            archive_file(args.source, args.name, args.root)
        else:
            fetch_file(args.name, args.root, args.target, args.data_directory)
    except Exception as exc:
        print("WAL operation failed: " + type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
