"""Protected storage, integrity and standard OpenSSL CMS envelope handling."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import stat
import subprocess


class BackupError(RuntimeError):
    """A safe diagnostic suitable for status records."""


def checked_path(path: Path, *, directory: bool = False) -> Path:
    path = Path(os.path.abspath(path))
    for part in reversed((path, *path.parents)):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise BackupError("Links and reparse points are forbidden in backup paths")
    if not (path.is_dir() if directory else path.is_file()):
        raise BackupError("Unexpected backup path type")
    return path


def protected_directory(path: Path, allowed_sids=()) -> Path:
    return _protected_path(path, allowed_sids, directory=True)


def protected_file(path: Path, allowed_sids=()) -> Path:
    protected_directory(path.parent, allowed_sids)
    return _protected_path(path, allowed_sids, directory=False)


def _protected_path(path: Path, allowed_sids, *, directory: bool) -> Path:
    path = checked_path(path, directory=directory)
    if os.name == "nt":
        # Inspect the DACL without changing it. Unknown allow ACEs fail closed.
        script = """
$ErrorActionPreference='Stop'
$acl=Get-Acl -LiteralPath $env:XACIONA_BACKUP_CHECK_PATH
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$rules=@($acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]) |
  Where-Object {$_.AccessControlType -eq 'Allow'} | ForEach-Object {$_.IdentityReference.Value})
@{protected=$acl.AreAccessRulesProtected;current=$sid;owner=$acl.GetOwner([Security.Principal.SecurityIdentifier]).Value;allow=$rules} | ConvertTo-Json -Compress
"""
        env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR", "PATH"}}
        env["XACIONA_BACKUP_CHECK_PATH"] = str(path)
        try:
            result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                                    env=env, capture_output=True, text=True, check=True, timeout=15)
            import json
            acl = json.loads(result.stdout)
        except Exception:
            raise BackupError("Cannot verify backup directory DACL") from None
        # OWNER RIGHTS applies only to the verified owner of the protected root.
        allowed = {"S-1-5-18", "S-1-5-32-544", "S-1-3-4", acl["current"], *allowed_sids}
        if (directory and not acl["protected"]) or acl["owner"] not in allowed or not set(acl["allow"]) <= allowed:
            raise BackupError("Backup root requires a protected DACL with approved identities only")
    else:
        info = path.stat()
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise BackupError("Backup root must be owned by the current user and private")
    return path


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with checked_path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def run_tool(args: list[str], *, env=None, timeout=3600) -> None:
    try:
        result = subprocess.run(args, env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise BackupError(f"{Path(args[0]).stem} could not complete") from None
    if result.returncode:
        raise BackupError(f"{Path(args[0]).stem} exited with code {result.returncode}")


def cms_encrypt(openssl: Path, source: Path, output: Path, recipient: Path) -> None:
    checked_path(source)
    checked_path(recipient)
    if output.exists():
        raise BackupError("Encryption output already exists")
    run_tool([str(openssl), "cms", "-encrypt", "-binary", "-aes-256-gcm", "-in", str(source),
              "-outform", "DER", "-out", str(output), str(recipient)])
    if os.name != "nt":
        output.chmod(0o600)


def cms_decrypt(openssl: Path, source: Path, output: Path, recipient: Path, key: Path) -> None:
    for path in (source, recipient, key):
        checked_path(path)
    if output.exists():
        raise BackupError("Decryption output already exists")
    # Empty passphrase is explicit. Encrypted private keys require an approved
    # external key provider before this command can be used.
    run_tool([str(openssl), "cms", "-decrypt", "-binary", "-inform", "DER", "-in", str(source),
              "-recip", str(recipient), "-inkey", str(key), "-passin", "pass:",
              "-out", str(output)])
