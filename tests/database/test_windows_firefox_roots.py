import os

import pytest

from deployment import windows_firefox_roots as roots
from deployment import windows_native_runtime as rt

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows registry policy")


def test_existing_policy_is_never_overwritten(tmp_path, monkeypatch):
    monkeypatch.setattr(roots, "existing_policy", lambda: True)
    with pytest.raises(rt.NativeError, match="Existing Firefox policy"):
        roots.enable(tmp_path)
    assert not (tmp_path / "firefox-roots-policy.json").exists()


def test_policy_requires_consent_and_ownership(tmp_path, monkeypatch):
    monkeypatch.setattr(roots, "existing_policy", lambda: False)
    monkeypatch.setattr(roots.os.sys.stdin, "isatty", lambda: False)
    with pytest.raises(rt.NativeError, match="declined"):
        roots.enable(tmp_path)
    with pytest.raises(rt.NativeError, match="No XACIONA-owned"):
        roots.remove(tmp_path)
    assert not (tmp_path / "firefox-roots-policy.json").exists()
