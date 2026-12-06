"""Metadata-only upload policy used before any file bytes are transferred.

This phase deliberately does not inspect file contents. Phase 7.3 adds content
signature validation and later Layer 7 phases add quarantine and malware scanning.
"""
from __future__ import annotations

import re
from pathlib import Path

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")

# Formats already offered by XACIONA's existing attachment pickers, plus common
# safe media variants. This is an extension policy only; content verification
# is intentionally deferred to Phase 7.3.
ALLOWED_UPLOAD_EXTENSIONS = frozenset({
    # Images
    ".jpg", ".jpeg", ".png", ".gif", ".webp",
    # Video
    ".mp4", ".webm", ".mov", ".m4v", ".avi", ".mpeg", ".mpg", ".ogv", ".3gp",
    # Audio
    ".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus",
    # Documents and text formats already supported by the attachment picker
    ".pdf", ".docx", ".xlsx", ".pptx", ".txt", ".rtf", ".odt", ".ods", ".csv", ".md",
})

# These formats can execute code, contain active content/macros, or package
# arbitrary content. They are not transferred until a different global admin
# explicitly approves the metadata-only request.
REVIEW_REQUIRED_EXTENSIONS = frozenset({
    # Executables and installers
    ".exe", ".dll", ".msi", ".msp", ".mst", ".com", ".scr", ".pif", ".sys", ".cpl",
    ".app", ".dmg", ".pkg", ".deb", ".rpm", ".apk", ".aab", ".iso", ".img",
    # Scripts and command files
    ".bat", ".cmd", ".ps1", ".psm1", ".psd1", ".vbs", ".vbe", ".js", ".jse",
    ".ws", ".wsf", ".wsh", ".hta", ".sh", ".bash", ".zsh", ".fish", ".py", ".pyc",
    ".pyo", ".rb", ".pl", ".php", ".asp", ".aspx", ".jsp", ".cgi", ".jar", ".war", ".ear",
    # Browser-active or shortcut/configuration formats
    ".html", ".htm", ".xhtml", ".svg", ".lnk", ".url", ".scf", ".sct", ".reg", ".inf",
    # Macro-enabled and legacy Office formats that may contain macros
    ".doc", ".xls", ".ppt", ".docm", ".xlsm", ".pptm", ".dotm", ".xlam", ".ppam",
    # Archives are held for approval until archive inspection is introduced
    ".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".cab", ".zst",
})


def clean_upload_filename(name: str) -> str:
    """Reduce a client filename to a bounded basename without control chars."""
    raw = str(name or "").replace("\\", "/").split("/")[-1]
    cleaned = _CONTROL_CHARS.sub("", raw).strip()
    return cleaned[:200] or "file"


def evaluate_upload_policy(name: str) -> dict[str, str | bool]:
    """Return a deterministic metadata policy decision for a supplied filename.

    A restricted or unknown extension requests administrator review. No client
    MIME value is trusted here; it is recorded for administrator context only.
    """
    cleaned = clean_upload_filename(name)
    suffixes = [suffix.lower() for suffix in Path(cleaned).suffixes]
    extension = suffixes[-1] if suffixes else ""
    earlier_restricted = [suffix for suffix in suffixes[:-1] if suffix in REVIEW_REQUIRED_EXTENSIONS]

    if earlier_restricted:
        return {
            "requires_approval": True,
            "extension": extension or "(none)",
            "policy": "approval_required",
            "reason_code": "suspicious_double_extension",
            "reason": "The filename contains a restricted extension before its final extension.",
        }
    if extension in ALLOWED_UPLOAD_EXTENSIONS:
        return {
            "requires_approval": False,
            "extension": extension,
            "policy": "allowed_by_extension",
            "reason_code": "allowed_extension",
            "reason": "The filename extension is on the standard upload allowlist.",
        }
    if extension in REVIEW_REQUIRED_EXTENSIONS:
        return {
            "requires_approval": True,
            "extension": extension,
            "policy": "approval_required",
            "reason_code": "restricted_extension",
            "reason": "This file type requires approval from another global administrator before its contents can be uploaded.",
        }
    return {
        "requires_approval": True,
        "extension": extension or "(none)",
        "policy": "approval_required",
        "reason_code": "unknown_extension",
        "reason": "This file type is not on the standard upload allowlist and requires administrator review.",
    }
