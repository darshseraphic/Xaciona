"""Export tracked changes and untracked PG-9.4 source without staging files."""
import argparse
import subprocess
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[2]

    def git(*arguments: str) -> bytes:
        result = subprocess.run(["git", *arguments], cwd=repo, capture_output=True)
        if result.returncode not in (0, 1):
            raise RuntimeError(result.stderr.decode("utf-8", "replace"))
        return result.stdout

    untracked = git("ls-files", "--others", "--exclude-standard", "-z").decode("utf-8").split("\0")
    selected = []
    for name in untracked:
        lower = name.lower()
        if not name or lower.startswith("artifacts/"):
            continue
        if "pg94" in lower or "pg943" in lower or "pg-9.4" in lower or lower in {"scripts/__init__.py", "scripts/database/__init__.py"}:
            if Path(name).suffix.lower() in {".py", ".ps1", ".cmd", ".json", ".md"}:
                selected.append(name)
    patch = bytearray(git("diff", "--binary", "--no-ext-diff", "HEAD", "--"))
    for name in sorted(selected):
        patch.extend(git("diff", "--no-index", "--binary", "--no-ext-diff", "--", "NUL", name))
    args.output.write_bytes(patch)
    args.output.with_suffix(".scope.txt").write_text(
        "Tracked changes are the complete current HEAD-to-working-tree diff, including pre-existing edits.\n"
        "Untracked PG-9.4 files are included as new files. No index changes were made.\n"
        + "\n".join(sorted(selected)) + "\n", encoding="utf-8",
    )


if __name__ == "__main__":
    main()
