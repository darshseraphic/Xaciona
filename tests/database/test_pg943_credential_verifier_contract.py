from pathlib import Path


def test_pg943_credential_verifier_is_read_only_and_does_not_emit_secret_material():
    script = Path("scripts/database/windows/PG94-Test-CredentialStore.ps1").read_text(encoding="utf-8")
    lowered = script.lower()

    assert "convertto-securestring -string $protectedtext" in lowered
    assert "$securevalue.dispose()" in lowered
    assert "areaccessrulesprotected" in lowered
    assert "reparsepoint" in lowered
    assert "secret_material_reported = $false" in lowered
    assert "postgres_passwords_changed = $false" in lowered
    assert "database_accessed = $false" in lowered
    assert "production_cutover_authorized = $false" in lowered

    forbidden = (
        "convertto-xacionasecretplaintext",
        "get-orcreate-xacionaprotectedcredential",
        "set-xacionaprivatefileacl",
        "alter role",
        "psql.exe",
        "xaciona_db_password",
    )
    assert not any(value in lowered for value in forbidden)


def test_pg943_verifier_does_not_traverse_reparse_secrets_directory():
    script = Path("scripts/database/windows/PG94-Test-CredentialStore.ps1").read_text(encoding="utf-8")
    assert "$DirectoryRegular -and (Test-Path -LiteralPath $Path -PathType Leaf)" in script


def test_pg943_verifier_keeps_privileged_role_credentials_out_of_app_profile():
    script = Path("scripts/database/windows/PG94-Test-CredentialStore.ps1").read_text(encoding="utf-8").lower()
    assert "not_present_in_runtime_profile" in script
    assert "$privilegedcredentialspresent" in script
    assert "privileged_credentials_exposed_to_application_runtime" in script
    assert "only xaciona_app may be available to the application identity" in script
