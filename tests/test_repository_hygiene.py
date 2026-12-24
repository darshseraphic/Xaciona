from __future__ import annotations

import subprocess
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_diagnostic_utility_is_out_of_repository_root_and_still_runnable() -> None:
    assert not (PROJECT_ROOT / "PG6-Storage-Diagnostic.py").exists()
    assert (PROJECT_ROOT / "tools" / "diagnostics" / "pg6_storage_diagnostic.py").is_file()

    result = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "tools" / "diagnostics" / "pg6_storage_diagnostic.py"),
            "--help",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "PG-6 source storage diagnostic" in result.stdout


def test_repository_has_no_accidental_saved_diff_in_root() -> None:
    assert not (PROJECT_ROOT / "cls").exists()


def test_ci_and_container_deployment_files_are_present_and_sqlite_first() -> None:
    workflow = PROJECT_ROOT / ".github" / "workflows" / "ci.yml"
    dockerfile = PROJECT_ROOT / "Dockerfile"
    compose_file = PROJECT_ROOT / "compose.yaml"
    deployment_doc = PROJECT_ROOT / "docs" / "DOCKER-DEPLOYMENT.md"

    assert workflow.is_file()
    assert dockerfile.is_file()
    assert compose_file.is_file()
    assert deployment_doc.is_file()

    compose_text = compose_file.read_text(encoding="utf-8")
    assert "XACIONA_DB_BACKEND: sqlite" in compose_text
    assert "xaciona-data:/app/data" in compose_text
    assert "postgres:" not in compose_text

    dockerfile_text = dockerfile.read_text(encoding="utf-8")
    assert "USER 10001:10001" in dockerfile_text


def test_readme_keeps_production_cutover_gate_explicit() -> None:
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    assert "SQLite remains the production application database" in readme
    assert "PG-10 production cutover remains a separate, unauthorized gate" in readme
    assert "Docker Compose deployment" in readme
