"""Strict validation helpers for the pinned PostgreSQL installer manifest.

This module does not download or execute software. Runtime acquisition and
Authenticode verification are handled by the Windows PowerShell provisioner.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse


class InstallerManifestError(ValueError):
    """Raised when installer metadata is incomplete or unsafe."""


_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_VERSION_RE = re.compile(r"^(?P<major>\d+)\.(?P<minor>\d+)(?:\.(?P<patch>\d+))?$")
_FILENAME_RE = re.compile(r"^postgresql-(?P<version>\d+\.\d+)-(?P<revision>\d+)-windows-x64\.exe$")
_ALLOWED_DOWNLOAD_HOST = "get.enterprisedb.com"


def _require(mapping: Mapping[str, Any], key: str, context: str) -> Any:
    if key not in mapping:
        raise InstallerManifestError(f"Missing {context}.{key} in installer manifest.")
    return mapping[key]


def parse_server_version(value: str) -> tuple[int, int, int]:
    """Parse PostgreSQL's modern major.minor[.patch] version notation."""
    match = _VERSION_RE.fullmatch(str(value).strip())
    if not match:
        raise InstallerManifestError(f"Invalid PostgreSQL version: {value!r}.")
    return (
        int(match.group("major")),
        int(match.group("minor")),
        int(match.group("patch") or 0),
    )


def is_compatible_server_version(version: str, manifest: Mapping[str, Any]) -> bool:
    """Return whether a server is at least the pinned minor in the same major."""
    minimum = parse_server_version(
        str(manifest["release"]["minimum_compatible_server_version"])
    )
    pinned = parse_server_version(str(manifest["release"]["version"]))
    candidate = parse_server_version(version)
    policy = manifest["policy"]
    allowed_majors = {int(item) for item in policy["allowed_major_versions"]}
    if candidate[0] not in allowed_majors:
        return False
    if candidate < minimum:
        return bool(policy.get("allow_older_minor", False))
    if candidate[0] == pinned[0] and candidate[1] > pinned[1]:
        return bool(policy.get("allow_newer_minor_within_same_major", False))
    return candidate[0] == pinned[0]


def validate_installer_manifest(manifest: Mapping[str, Any]) -> None:
    """Validate required fields and constrain installer URLs to EDB HTTPS."""
    if not isinstance(manifest, Mapping):
        raise InstallerManifestError("Installer manifest root must be a JSON object.")
    if _require(manifest, "schema_version", "root") != 1:
        raise InstallerManifestError("Unsupported installer manifest schema_version.")
    if _require(manifest, "product", "root") != "PostgreSQL":
        raise InstallerManifestError("Installer manifest product must be PostgreSQL.")
    if _require(manifest, "vendor", "root") != "EnterpriseDB":
        raise InstallerManifestError("Installer manifest vendor must be EnterpriseDB.")
    if _require(manifest, "platform", "root") != "windows-x64":
        raise InstallerManifestError("Only the windows-x64 installer is approved in PG-2.")

    release = _require(manifest, "release", "root")
    installer = _require(manifest, "installer", "root")
    policy = _require(manifest, "policy", "root")
    if not all(isinstance(item, Mapping) for item in (release, installer, policy)):
        raise InstallerManifestError("release, installer and policy must be JSON objects.")

    version = str(_require(release, "version", "release"))
    major, minor, _patch = parse_server_version(version)
    if major != int(_require(release, "major", "release")):
        raise InstallerManifestError("release.major does not match release.version.")
    if minor != int(_require(release, "minor", "release")):
        raise InstallerManifestError("release.minor does not match release.version.")
    revision = int(_require(release, "packaging_revision", "release"))
    if revision < 1:
        raise InstallerManifestError("release.packaging_revision must be positive.")

    filename = str(_require(installer, "filename", "installer"))
    filename_match = _FILENAME_RE.fullmatch(filename)
    if not filename_match:
        raise InstallerManifestError("Installer filename is not an approved EDB Windows x64 filename.")
    if filename_match.group("version") != version:
        raise InstallerManifestError("Installer filename version does not match release.version.")
    if int(filename_match.group("revision")) != revision:
        raise InstallerManifestError("Installer filename revision does not match release.packaging_revision.")

    for url_key in ("download_url", "checksum_url"):
        parsed = urlparse(str(_require(installer, url_key, "installer")))
        if (
            parsed.scheme != "https"
            or parsed.hostname != _ALLOWED_DOWNLOAD_HOST
            or parsed.port not in (None, 443)
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise InstallerManifestError(
                f"installer.{url_key} must be an HTTPS URL on {_ALLOWED_DOWNLOAD_HOST}."
            )
        if parsed.path != f"/postgresql/{filename}{'.sha256' if url_key == 'checksum_url' else ''}":
            raise InstallerManifestError(f"installer.{url_key} path does not match installer.filename.")

    expected_checksum_url = str(installer["download_url"]) + ".sha256"
    if str(installer["checksum_url"]) != expected_checksum_url:
        raise InstallerManifestError("checksum_url must be the pinned installer URL plus .sha256.")
    checksum = str(_require(installer, "sha256", "installer"))
    if not _SHA256_RE.fullmatch(checksum):
        raise InstallerManifestError("installer.sha256 must contain exactly 64 hexadecimal characters.")
    max_bytes = int(_require(installer, "maximum_download_bytes", "installer"))
    if max_bytes <= 0:
        raise InstallerManifestError("installer.maximum_download_bytes must be positive.")

    signature = _require(installer, "authenticode", "installer")
    if not isinstance(signature, Mapping) or signature.get("required") is not True:
        raise InstallerManifestError("Authenticode signature verification must be required.")
    signer = str(_require(signature, "expected_signer_simple_name", "installer.authenticode")).strip()
    if signer != "EnterpriseDB Corporation":
        raise InstallerManifestError("The Authenticode signer simple name must exactly equal EnterpriseDB Corporation.")

    allowed_majors = policy.get("allowed_major_versions")
    if not isinstance(allowed_majors, list) or major not in [int(item) for item in allowed_majors]:
        raise InstallerManifestError("Pinned installer major is not listed in allowed_major_versions.")
    if policy.get("automatic_upgrade") is not False:
        raise InstallerManifestError("Automatic PostgreSQL upgrades must remain disabled.")
    if policy.get("automatic_reinitialization") is not False:
        raise InstallerManifestError("Automatic cluster reinitialization must remain disabled.")

    minimum = str(_require(release, "minimum_compatible_server_version", "release"))
    min_major, min_minor, _ = parse_server_version(minimum)
    if (min_major, min_minor) != (major, minor):
        raise InstallerManifestError(
            "Minimum compatible server version must match the pinned PostgreSQL minor release."
        )
    if policy.get("allow_older_minor") is not False:
        raise InstallerManifestError("Older PostgreSQL minor releases must remain incompatible.")
    if policy.get("allow_newer_minor_within_same_major") is not True:
        raise InstallerManifestError("Newer PostgreSQL minor releases within the pinned major must remain compatible.")


def parse_sha256_sidecar(text: str, expected_filename: str) -> str:
    """Parse the standard EDB '<hash>  <filename>' checksum sidecar."""
    parts = str(text).strip().split()
    if len(parts) != 2:
        raise InstallerManifestError("EDB standard checksum sidecar must contain a SHA-256 and filename.")
    digest, filename = parts
    if not _SHA256_RE.fullmatch(digest):
        raise InstallerManifestError("EDB checksum sidecar does not contain a valid SHA-256.")
    if filename.lstrip("*") != expected_filename:
        raise InstallerManifestError("EDB checksum sidecar names a different installer than the pinned manifest.")
    return digest.lower()


def load_installer_manifest(path: str | Path | None = None) -> dict[str, Any]:
    """Load and validate the repository's pinned installer manifest."""
    if path is None:
        path = Path(__file__).resolve().parents[2] / "scripts" / "database" / "common" / "installer-manifest.json"
    manifest_path = Path(path)
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InstallerManifestError(f"Could not read installer manifest: {manifest_path}") from exc
    validate_installer_manifest(manifest)
    return manifest
