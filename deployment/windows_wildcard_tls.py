"""Issue multi-address HTTPS leaves under an existing, compatible XACIONA CA."""
import ipaddress
import json
import os

from deployment import windows_access_tls as access, windows_lan as lan
from deployment import windows_native_runtime as rt, windows_web_tls as web


def permits(ca, names, addresses):
    from cryptography import x509
    try:
        constraints = ca.extensions.get_extension_for_class(x509.NameConstraints).value
    except x509.ExtensionNotFound:
        return True
    def matches(value, subtree):
        if isinstance(subtree, x509.DNSName) and isinstance(value, str):
            suffix = subtree.value.lower().lstrip(".")
            return value.lower() == suffix or value.lower().endswith("." + suffix)
        if isinstance(subtree, x509.IPAddress) and not isinstance(value, str):
            return value.version == subtree.value.version and value in subtree.value
        return False
    values = [*names, *(ipaddress.ip_address(a) for a in addresses)]
    for value in values:
        kind = x509.DNSName if isinstance(value, str) else x509.IPAddress
        permitted = [s for s in (constraints.permitted_subtrees or []) if isinstance(s, kind)]
        if permitted and not any(matches(value, s) for s in permitted):
            return False
        if any(matches(value, s) for s in (constraints.excluded_subtrees or [])):
            return False
    return True


def existing_lan_authority(home):
    """Prefer the current CA; preserve inaccessible or incomplete older layouts."""
    for namespace in ("lan-access-v3", "lan-access-v2"):
        directory = home / namespace
        try:
            rt.reject_links(directory)
            with os.scandir(directory) as entries:
                names = {entry.name for entry in entries}
        except FileNotFoundError:
            continue
        except PermissionError:
            if namespace == "lan-access-v3":
                raise rt.NativeError("The current LAN CA directory is inaccessible. Preserve it and review its permissions.") from None
            continue
        authority = directory / "authority"
        if "authority" in names and all((authority / f).is_file() for f in ("ca.pem", "ca.cer", "ca-key.dpapi")):
            return authority
        if namespace == "lan-access-v3":
            raise rt.NativeError("The current LAN CA directory is incomplete. Preserve it for recovery.")
    return None


def ensure(home, marker, addresses, *, allow_new_ca=False):
    names = (web.PRIMARY,)
    addresses = tuple(sorted({"127.0.0.1", *addresses}))
    _, _, authority, _, ca, key, _ = web._load(home)
    if not permits(ca, names, addresses):
        root = existing_lan_authority(home)
        if root is not None:
            authority = root
            ca, key = web._read_authority(root)
        elif allow_new_ca:
            # The launcher has already obtained LAN consent. Keep the existing
            # loopback CA and any inaccessible older LAN material untouched.
            print("Preparing a separate protected LAN certificate authority.", flush=True)
            access.ensure(home, "lan-access-v3", (web.PRIMARY, lan.hostname(marker)),
                          addresses, ("127.0.0.1/32", *(str(n) for n in lan.PRIVATE)))
            authority = home / "lan-access-v3" / "authority"
            ca, key = web._read_authority(authority)
        else:
            raise rt.NativeError("The existing web CA permits loopback only. Use --lan to approve a separate LAN CA while preserving it.")
    if not permits(ca, names, addresses):
        raise rt.NativeError("The available CA does not permit these LAN addresses.")
    if ca.not_valid_after_utc <= web._now() + web.CA_ROTATE_BEFORE:
        raise rt.NativeError("The existing CA requires an explicitly planned rotation.")
    root = home / "wildcard-tls"
    rt.reject_links(root)
    if not root.exists():
        root.mkdir()
        (root / "leaves").mkdir()
    pointer = root / "active.json"
    rt.reject_links(pointer)
    fingerprint = ca.fingerprint(__import__("cryptography.hazmat.primitives.hashes", fromlist=["SHA256"]).SHA256()).hex()
    leaf = None
    if pointer.exists():
        try:
            active = json.loads(pointer.read_text(encoding="utf-8"))
            candidate = root / "leaves" / web._read_id(active["leaf"])
            if active["ca"] == fingerprint and active["addresses"] == list(addresses):
                cert = web._validate_leaf(candidate, ca, dns_names=names, addresses=addresses)
                if cert.not_valid_after_utc > web._now() + web.RENEW_BEFORE:
                    leaf = candidate
        except (ValueError, OSError, KeyError, TypeError):
            raise rt.NativeError("LAN TLS metadata is incomplete. Restore the matching backup.") from None
    if leaf is None:
        ident = web._id()
        leaf = root / "leaves" / ident
        web._leaf(leaf, ca, key, dns_names=names, addresses=addresses)
        web._validate_leaf(leaf, ca, dns_names=names, addresses=addresses)
        rt.write_json(pointer, {"leaf": ident, "ca": fingerprint, "addresses": list(addresses)})
    return authority / "ca.cer", authority / "ca.pem", leaf / "server.pem", leaf / "server.key"
