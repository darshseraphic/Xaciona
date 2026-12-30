import os
import subprocess
import sys
from pathlib import Path

from scripts.database.pg94_regression_verify import build_test_environment


ROOT = Path(__file__).resolve().parents[2]


def test_environment_is_allowlisted_and_sqlite_only(tmp_path):
    parent = {
        "Path": os.environ.get("PATH", ""), "XACIONA_DB_PASSWORD": "synthetic-secret",
        "XACIONA_PG94_WARNING_WEBHOOK_URL": "synthetic-url",
        "XACIONA_PG94_CRITICAL_WEBHOOK_URL": "synthetic-url",
        "XACIONA_PG94_ESCALATION_WEBHOOK_URL": "synthetic-url",
        "PGSERVICE": "synthetic-service", "PGOPTIONS": "synthetic-options",
        "PGSSLMODE": "require", "DATABASE_URL": "synthetic-dsn", "POSTGRES_URL": "synthetic-dsn",
        "PYTEST_ADDOPTS": "--bad", "PYTHONPATH": "synthetic-path", "HTTPS_PROXY": "synthetic-proxy",
    }
    env = build_test_environment(parent, tmp_path, ROOT)
    assert env["XACIONA_DB_BACKEND"] == env["DATABASE_BACKEND"] == "sqlite"
    assert env["XACIONACHAT_DATA"] == str(tmp_path / "application")
    assert not (set(parent) - {"Path", "PYTHONPATH"}) & set(env)
    assert env["PYTHONPATH"].split(os.pathsep) == [str(ROOT / "scripts/database/pg94_test_guard"), str(ROOT)]
    assert not any(value.startswith("synthetic-") for value in env.values())


def test_child_rejects_external_sqlite_and_network(tmp_path):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    env = build_test_environment(os.environ, allowed, ROOT)
    code = """
import os, socket, sqlite3, sys
from pathlib import Path
assert getattr(sys, '_xaciona_sqlite_guard_active', False)
for name in os.environ:
    assert not name.upper().startswith(('PG', 'XACIONA_PG', 'POSTGRES', 'DATABASE_')) or name in ('DATABASE_BACKEND',), name
    assert not name.upper().startswith('XACIONA_DB_') or name == 'XACIONA_DB_BACKEND', name
root = Path(os.environ['XACIONA_TEST_SQLITE_ROOT'])
sqlite3.connect(root / 'allowed.db').close()
for target in (root.parent / 'outside.db', (root.parent / 'outside-uri.db').as_uri() + '?mode=ro'):
    try:
        sqlite3.connect(target, uri=True)
    except PermissionError:
        pass
    else:
        raise AssertionError('outside SQLite connection was allowed')
try:
    socket.getaddrinfo('example.invalid', 443)
except PermissionError:
    pass
else:
    raise AssertionError('external DNS was allowed')
assert not (root.parent / 'outside.db').exists()
"""
    subprocess.run([sys.executable, "-c", code], env=env, cwd=ROOT, check=True, capture_output=True)
