from __future__ import annotations

from tools.database_migration.pg7_key_provision import _safe_exception_diagnostic


def test_nameerror_diagnostic_reports_only_identifier_and_safe_frames():
    try:
        exec("raise NameError(\"name 'private_value' is not defined\")")
    except NameError as exc:
        # Python may not populate NameError.name when constructed manually.
        exc.name = "private_value"
        diagnostic = _safe_exception_diagnostic(exc)

    assert diagnostic["exception_type"] == "NameError"
    assert diagnostic["missing_name"] == "private_value"
    assert diagnostic["frames"]
    assert all(set(frame) == {"file", "function", "line"} for frame in diagnostic["frames"])
    assert "private_value" not in str(diagnostic["frames"])


def test_nameerror_diagnostic_suppresses_non_identifier_name():
    try:
        raise NameError("sanitized")
    except NameError as exc:
        exc.name = "secret value with spaces"
        diagnostic = _safe_exception_diagnostic(exc)

    assert "missing_name" not in diagnostic
