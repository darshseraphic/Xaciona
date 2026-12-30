"""Run the full pytest suite with isolated SQLite paths and durable evidence."""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping
from uuid import uuid4


_RUNTIME_ENV = frozenset({
    "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "SYSTEMDRIVE",
    "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS", "OS", "LANG", "LC_ALL", "LC_CTYPE",
    "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH",
})


def build_test_environment(parent: Mapping[str, str], temporary: Path, repo: Path) -> dict[str, str]:
    """Construct a minimal child environment without inherited database or alert settings."""
    env = {key.upper(): value for key, value in parent.items() if key.upper() in _RUNTIME_ENV}
    home = temporary / "home"
    env.update({
        "TEMP": str(temporary), "TMP": str(temporary), "TMPDIR": str(temporary),
        "HOME": str(home), "USERPROFILE": str(home),
        "LOCALAPPDATA": str(home / "local"), "APPDATA": str(home / "roaming"),
        "XACIONA_TEST_SQLITE_ROOT": str(temporary),
        "XACIONACHAT_DATA": str(temporary / "application"),
        "XACIONA_DB_BACKEND": "sqlite", "DATABASE_BACKEND": "sqlite",
        "XACIONA_DISABLE_BACKGROUND_MAINTENANCE": "true",
        "PYTHONPATH": os.pathsep.join((str(repo / "scripts" / "database" / "pg94_test_guard"), str(repo))),
        "PYTHONNOUSERSITE": "1", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
    })
    return env


def main() -> int:
    repo = Path(__file__).resolve().parents[2]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output = repo / "artifacts" / "pg94-regression" / f"{stamp}-{uuid4().hex[:8]}"
    temporary = output / "tmp"
    temporary.mkdir(parents=True)
    for directory in ("home/local", "home/roaming"):
        (temporary / directory).mkdir(parents=True)
    env = build_test_environment(os.environ, temporary, repo)
    code = "import sys; assert getattr(sys, '_xaciona_sqlite_guard_active', False), 'SQLite guard unavailable'; import pytest; sys.exit(pytest.main(sys.argv[1:]))"
    command = [sys.executable, "-c", code, "-q", "-p", "no:cacheprovider", "--basetemp", str(temporary / "pytest"), "--junitxml", str(output / "junit.xml"), *sys.argv[1:]]
    with (output / "pytest-output.log").open("wb") as log:
        process = subprocess.Popen(command, cwd=repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        assert process.stdout is not None
        for chunk in iter(lambda: process.stdout.read1(8192), b""):
            log.write(chunk)
            log.flush()
            sys.stdout.buffer.write(chunk)
            sys.stdout.buffer.flush()
        result = process.wait()
    (output / "exit-code.txt").write_text(str(result) + "\n", encoding="utf-8")
    print(f"Regression evidence: {output}")
    return result


if __name__ == "__main__":
    raise SystemExit(main())
