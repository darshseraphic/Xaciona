from __future__ import annotations

import copy

import pytest

from tools.database_provisioning.manifest import (
    InstallerManifestError,
    is_compatible_server_version,
    load_installer_manifest,
    parse_sha256_sidecar,
    validate_installer_manifest,
)


def test_pinned_edb_manifest_is_valid_and_uses_fixed_artifact():
    manifest = load_installer_manifest()

    assert manifest["release"]["version"] == "18.7"
    assert manifest["release"]["packaging_revision"] == 3
    assert manifest["installer"]["filename"] == "postgresql-18.7-3-windows-x64.exe"
    assert manifest["installer"]["sha256"] == (
        "9ee23b8c189ea41d04c7b65d71cdaead1ed09255ebf038cc6b36e0d1d40b5980"
    )
    assert manifest["installer"]["authenticode"]["required"] is True
    assert manifest["installer"]["authenticode"]["expected_signer_simple_name"] == "EnterpriseDB Corporation"


def test_installer_manifest_rejects_non_edb_download_hosts():
    manifest = copy.deepcopy(load_installer_manifest())
    manifest["installer"]["download_url"] = (
        "https://evil.example/postgresql/postgresql-18.7-3-windows-x64.exe"
    )

    with pytest.raises(InstallerManifestError, match="get.enterprisedb.com"):
        validate_installer_manifest(manifest)


def test_installer_manifest_rejects_checksum_drift_or_missing_hash():
    manifest = copy.deepcopy(load_installer_manifest())
    manifest["installer"]["sha256"] = ""

    with pytest.raises(InstallerManifestError, match="64 hexadecimal"):
        validate_installer_manifest(manifest)


def test_installer_manifest_rejects_unpinned_filename_revision():
    manifest = copy.deepcopy(load_installer_manifest())
    manifest["installer"]["filename"] = "postgresql-18.7-4-windows-x64.exe"

    with pytest.raises(InstallerManifestError, match="revision"):
        validate_installer_manifest(manifest)


def test_installer_manifest_requires_authenticode_verification():
    manifest = copy.deepcopy(load_installer_manifest())
    manifest["installer"]["authenticode"]["required"] = False

    with pytest.raises(InstallerManifestError, match="Authenticode"):
        validate_installer_manifest(manifest)


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("18.7", True),
        ("18.8", True),
        ("18.6", False),
        ("18.0", False),
        ("19.0", False),
        ("17.12", False),
    ],
)
def test_server_compatibility_requires_supported_major_and_minimum_minor(version, expected):
    manifest = load_installer_manifest()
    assert is_compatible_server_version(version, manifest) is expected


def test_server_compatibility_rejects_malformed_version():
    manifest = load_installer_manifest()
    with pytest.raises(InstallerManifestError, match="Invalid PostgreSQL version"):
        is_compatible_server_version("18.latest", manifest)


def test_edb_sha256_sidecar_is_parsed_and_filename_checked():
    filename = "postgresql-18.7-3-windows-x64.exe"
    digest = "9ee23b8c189ea41d04c7b65d71cdaead1ed09255ebf038cc6b36e0d1d40b5980"

    assert parse_sha256_sidecar(f"{digest}  {filename}\n", filename) == digest
    with pytest.raises(InstallerManifestError, match="different installer"):
        parse_sha256_sidecar(f"{digest}  another-installer.exe\n", filename)


def test_checksum_parser_rejects_malformed_sidecar():
    with pytest.raises(InstallerManifestError, match="standard"):
        parse_sha256_sidecar("not a valid checksum file", "installer.exe")


def test_installer_manifest_rejects_nonstandard_https_port():
    manifest = copy.deepcopy(load_installer_manifest())
    manifest["installer"]["download_url"] = (
        "https://get.enterprisedb.com:8443/postgresql/postgresql-18.7-3-windows-x64.exe"
    )

    with pytest.raises(InstallerManifestError, match="HTTPS URL"):
        validate_installer_manifest(manifest)


def test_installer_manifest_requires_minimum_version_to_match_pinned_minor():
    manifest = copy.deepcopy(load_installer_manifest())
    manifest["release"]["minimum_compatible_server_version"] = "18.6"

    with pytest.raises(InstallerManifestError, match="must match the pinned"):
        validate_installer_manifest(manifest)


def test_installer_manifest_keeps_older_minor_and_auto_upgrade_disabled():
    manifest = copy.deepcopy(load_installer_manifest())
    manifest["policy"]["allow_older_minor"] = True

    with pytest.raises(InstallerManifestError, match="Older PostgreSQL minor"):
        validate_installer_manifest(manifest)
