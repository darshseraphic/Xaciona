"""Keep public GitHub Actions checks portable and non-destructive."""
from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = PROJECT_ROOT / ".github" / "workflows" / "ci.yml"
DEV_REQUIREMENTS = PROJECT_ROOT / "requirements-dev.txt"
README = PROJECT_ROOT / "README.md"


def _workflow_text() -> str:
    assert WORKFLOW.is_file(), "The public GitHub Actions CI workflow is missing."
    return WORKFLOW.read_text(encoding="utf-8")


def test_public_ci_runs_for_push_pull_request_and_manual_validation() -> None:
    workflow = _workflow_text()
    assert "push:" in workflow
    assert "pull_request:" in workflow
    assert "workflow_dispatch:" in workflow
    assert "permissions:\n  contents: read" in workflow


def test_python_ci_is_sqlite_isolated_and_publishes_test_reports() -> None:
    workflow = _workflow_text()
    requirements = DEV_REQUIREMENTS.read_text(encoding="utf-8").lower()
    assert "XACIONA_DB_BACKEND: sqlite" in workflow
    assert "python -m pytest tests/ -q" in workflow
    assert "--tb=long" in workflow
    assert "--junitxml=test-results.xml" in workflow
    assert "--cov=app" in workflow
    assert "coverage.xml" in workflow
    assert "actions/upload-artifact@v7" in workflow
    assert "pytest-cov>=7.1,<8" in requirements
    assert "import pytest_cov, coverage" in workflow


def test_public_ci_uses_node24_compatible_first_party_actions() -> None:
    workflow = _workflow_text()
    assert "actions/checkout@v7" in workflow
    assert "actions/setup-python@v7" in workflow
    assert "actions/setup-node@v7" in workflow
    assert "actions/upload-artifact@v7" in workflow


def test_public_ci_does_not_run_operator_only_postgresql_acceptance() -> None:
    workflow = _workflow_text().lower()
    forbidden = (
        "pg9-run-runtimeacceptance.ps1",
        "pg9-run-recoveryacceptance.ps1",
        "xaciona_pg42_test",
        "xaciona_pg92_migrator_password",
        "xaciona_app_password",
    )
    for marker in forbidden:
        assert marker not in workflow, f"Public CI must not depend on operator-only item: {marker}"


def test_public_ci_validates_frontend_and_sqlite_first_container_without_deploying() -> None:
    workflow = _workflow_text().lower()
    assert "node --check" in workflow
    assert "app/static" in workflow
    assert "docker compose config --quiet" in workflow
    assert "docker build --pull --tag xaciona:ci" in workflow
    assert "docker push" not in workflow
    assert "docker/login-action" not in workflow
    assert "azure/webapps-deploy" not in workflow
    assert "appleboy/ssh-action" not in workflow


def test_readme_explains_visitor_visible_ci_and_manual_database_gates() -> None:
    readme = README.read_text(encoding="utf-8")
    assert "actions/workflows/ci.yml" in readme
    assert "JUnit" in readme or "junit" in readme
    assert "PostgreSQL application runtime acceptance" in readme
    assert "not run by public ci" in readme.lower()
