"""Issue access-mode web certificates without replacing existing installation keys."""
import ipaddress
import json
import os
from pathlib import Path
import re
import uuid

from deployment import windows_native_runtime as rt, windows_web_tls as web


def ensure(home, namespace, names, addresses, networks):
    """Keep each access mode's CA separate and retain old leaf generations."""
    if not re.fullmatch(r"[a-z0-9-]+", namespace):
        raise ValueError("Invalid TLS namespace")
    root = home / namespace
    rt.reject_links(root)
    if not root.exists():
        # Moving a Windows TemporaryDirectory can retain its restrictive DACL.
        # Stage directly beneath the protected installation directory so the
        # new directory inherits the installation's approved permissions.
        stage = home / (".{0}-{1}.pending".format(namespace, uuid.uuid4().hex))
        rt.reject_links(stage)
        stage.mkdir()
        web._authority(stage / "authority", dns_names=names, networks=networks)
        (stage / "leaves").mkdir()
        rt.write_json(stage / "scope.json", {"names": list(names), "networks": list(networks)})
        # Keep an interrupted stage for recovery; never replace an existing CA.
        if root.exists():
            raise rt.NativeError("Access CA destination already exists; preserve it for recovery.")
        web._publish_new_directory(stage, root)
    try:
        for item in ("scope.json", "active.json", "authority", "leaves"):
            rt.reject_links(root / item)
        scope = json.loads((root / "scope.json").read_text(encoding="utf-8"))
        if scope != {"names": list(names), "networks": list(networks)}:
            raise rt.NativeError("Access certificate scope changed. Preserve the existing CA and plan a separate rotation.")
        ca, key = web._read_authority(root / "authority")
        if ca.not_valid_after_utc <= web._now() + web.CA_ROTATE_BEFORE:
            raise rt.NativeError("Access CA needs an explicitly planned rotation.")
        pointer = root / "active.json"
        leaf = None
        if pointer.exists():
            active = json.loads(pointer.read_text(encoding="utf-8"))
            leaf = root / "leaves" / web._read_id(active["leaf"])
            rt.reject_links(leaf)
            if active["addresses"] != list(addresses):
                leaf = None
            elif web._validate_leaf(leaf, ca, dns_names=names, addresses=addresses).not_valid_after_utc <= web._now() + web.RENEW_BEFORE:
                leaf = None
        if leaf is None:
            ident = web._id()
            leaf = root / "leaves" / ident
            web._leaf(leaf, ca, key, dns_names=names, addresses=addresses)
            web._validate_leaf(leaf, ca, dns_names=names, addresses=addresses)
            rt.write_json(pointer, {"leaf": ident, "addresses": list(addresses)})
    except (OSError, ValueError, KeyError, TypeError):
        raise rt.NativeError("Access TLS metadata is incomplete. Restore the matching backup.") from None
    return root / "authority" / "ca.cer", root / "authority" / "ca.pem", leaf / "server.pem", leaf / "server.key"
