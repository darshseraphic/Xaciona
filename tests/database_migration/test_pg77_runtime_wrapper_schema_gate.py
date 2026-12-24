from pathlib import Path


def test_pg77_powershell_wrapper_requires_migration_0004():
    root = Path(__file__).resolve().parents[2]
    script = root / "scripts" / "database" / "windows" / "PG7-Run-RuntimeAcceptance.ps1"
    text = script.read_text(encoding="utf-8")
    assert "$P76.schema_migrations.current_version -ne '0004'" in text
    assert "$P76.schema_migrations.current_version -ne '0003'" not in text
    assert "$P76.security_functions_installed -ne $true" in text
    assert "$P76.audit_chain.status -ne 'verified'" in text
