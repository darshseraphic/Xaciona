from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_dev_environment_installs_current_pytest_coverage_plugin():
    requirements = (ROOT / "requirements-dev.txt").read_text(encoding="utf-8").lower()
    assert "pytest-cov>=7.1,<8" in requirements


def test_workflow_validates_coverage_plugin_before_running_tests():
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "Verify test and coverage tooling" in workflow
    assert "import pytest_cov, coverage" in workflow
    assert workflow.index("Verify test and coverage tooling") < workflow.index("Run SQLite-backed test suite")


def test_workflow_keeps_failure_diagnostics_and_always_uploads_junit():
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "--tb=long" in workflow
    assert "-ra" in workflow
    assert "if: always()" in workflow
    assert "test-results.xml" in workflow
