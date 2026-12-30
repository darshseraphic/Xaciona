"""Run each Python/Node test module in isolation and retain local-only evidence.

Integration runners requiring explicit infrastructure are inventoried separately.
The ordinary SQLite suite uses the same guard as the regression verifier.
"""
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import hashlib
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4
import xml.etree.ElementTree as ET

from scripts.database.pg94_regression_verify import build_test_environment

ROOT = Path(__file__).resolve().parents[2]


def discover():
    roots = [p for p in (ROOT / "test", ROOT / "tests") if p.is_dir()]
    files = sorted({p for root in roots for p in root.rglob("*") if p.is_file()
                    and not {"__pycache__", ".pytest_cache", "reports"}.intersection(p.parts)
                    and p.suffix not in (".pyc", ".pyo")})
    modules = [p for p in files if p.match("test_*.py") or p.match("*_test.py") or p.match("*.test.js") or p.match("*.Tests.ps1")]
    return files, modules


def run_module(path, output):
    name = str(path.relative_to(ROOT)).replace("\\", "/")
    folder = output / hashlib.sha256(name.encode()).hexdigest()[:20]
    folder.mkdir()
    temp = folder / "tmp"
    temp.mkdir()
    for sub in ("home/local", "home/roaming"):
        (temp / sub).mkdir(parents=True)
    env = build_test_environment(os.environ, temp, ROOT)
    node = shutil.which("node")
    if path.suffix == ".ps1":
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if not shell:
            return {"module": name, "status": "blocked", "reason": "PowerShell unavailable"}
        env.update(XACIONA_PESTER_PATH=str(path), XACIONA_PESTER_XML=str(folder / "junit.xml"))
        if os.environ.get("PSModulePath"):
            env["PSModulePath"] = os.environ["PSModulePath"]
        elif os.environ.get("ProgramFiles"):
            env["PSModulePath"] = str(Path(os.environ["ProgramFiles"]) / "WindowsPowerShell" / "Modules")
        if os.environ.get("ProgramFiles"):
            env["ProgramFiles"] = os.environ["ProgramFiles"]
        (temp / "programdata").mkdir()
        env["ProgramData"] = str(temp / "programdata")
        code = ("$ErrorActionPreference='Stop'; Import-Module Pester -ErrorAction Stop; "
                "$c=New-PesterConfiguration; $c.Run.Path=$env:XACIONA_PESTER_PATH; "
                "$c.TestResult.Enabled=$true; $c.TestResult.OutputPath=$env:XACIONA_PESTER_XML; "
                "$c.Run.PassThru=$true; $r=Invoke-Pester -Configuration $c; "
                "if (!$r -or $r.Result -ne 'Passed' -or $r.FailedCount -or $r.FailedContainersCount) {exit 1}")
        command = [shell, "-NoProfile", "-NonInteractive", "-Command", code]
    elif path.suffix == ".js":
        if not node:
            return {"module": name, "status": "blocked", "reason": "Node.js unavailable"}
        env["SPECRI_HOST"] = "127.0.0.1"
        command = [node, "--test", str(path)]
    else:
        code = "import sys; assert getattr(sys, '_xaciona_sqlite_guard_active', False); import pytest; sys.exit(pytest.main(sys.argv[1:]))"
        command = [sys.executable, "-c", code, "-q", "-p", "no:cacheprovider", "--basetemp", str(temp / "pytest"),
                   "--junitxml", str(folder / "junit.xml"), str(path)]
    try:
        with (folder / "output.log").open("wb") as log:
            result = subprocess.run(command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=600)
        status = "passed" if result.returncode == 0 else "failed"
        counts = {}
        if path.suffix == ".ps1" and (folder / "junit.xml").exists():
            root = ET.parse(folder / "junit.xml").getroot()
            counts = {"tests": int(root.get("total", 0)), "failures": int(root.get("failures", 0)),
                      "skipped": int(root.get("skipped", 0))}
            if counts["failures"]:
                status = "failed"
        elif (folder / "junit.xml").exists():
            suite = ET.parse(folder / "junit.xml").getroot().find("testsuite")
            if suite is not None:
                counts = {k: int(suite.get(k, 0)) for k in ("tests", "failures", "errors", "skipped")}
                counts["skip_reasons"] = sorted({s.get("message", "unspecified") for s in suite.iter("skipped")})
        elif path.suffix == ".js":
            tap = (folder / "output.log").read_text(encoding="utf-8", errors="replace")
            counts = {key: int(value) for key, value in re.findall(r"(?m)^(?:#|ℹ) (tests|pass|fail|skipped) (\d+)\s*$", tap)}
        return {"module": name, "status": status, "exit_code": result.returncode,
                "evidence": folder.name, **counts}
    except subprocess.TimeoutExpired:
        return {"module": name, "status": "blocked", "reason": "600-second timeout"}


def main():
    files, modules = discover()
    if "--powershell-only" in sys.argv[1:]:
        modules = [p for p in modules if p.suffix == ".ps1"]
    out = ROOT / "artifacts" / "release-audit" / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8])
    out.mkdir(parents=True)
    results = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(run_module, path, out) for path in modules]
        for future in as_completed(futures):
            results.append(future.result())
            print(f"Modules completed: {len(results)}/{len(modules)}", flush=True)
    report = {"module_count": len(modules), "executed_count": sum(r["status"] != "blocked" for r in results),
              "modules": sorted(results, key=lambda x: x["module"]),
              "archived_test_snapshots": [str(p.relative_to(ROOT)).replace("\\", "/") for p in files
                                          if ".Tests.PG" in p.name or p.name.endswith(".previous")],
              "explicit_integration_runners": [str(p.relative_to(ROOT)).replace("\\", "/") for p in files
                                               if "integration" in p.parts and p.suffix == ".py"
                                               and p.name != "__init__.py"],
              "supporting_files": [str(p.relative_to(ROOT)).replace("\\", "/") for p in files if p not in modules]}
    (out / "inventory.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("Local audit evidence:", out, flush=True)
    return int(any(r["status"] != "passed" for r in results))


if __name__ == "__main__":
    raise SystemExit(main())
