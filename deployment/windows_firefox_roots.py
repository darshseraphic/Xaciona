"""Optional Firefox Windows-root policy, with explicit consent and rollback.

Never changes an existing Firefox policy or a browser profile. Modern Firefox
normally uses Windows roots without this optional policy.
"""
import json
import os
from pathlib import Path

from deployment import windows_native_runtime as rt

POLICY = r"Software\Policies\Mozilla\Firefox"
CERTIFICATES = POLICY + r"\Certificates"
VALUE = "ImportEnterpriseRoots"


def policy_files():
    roots = [Path(p) for p in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
                               os.environ.get("LOCALAPPDATA")) if p]
    files = [p / "Mozilla Firefox/distribution/policies.json" for p in roots]
    import winreg
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\App Paths\firefox.exe") as key:
                files.append(Path(winreg.QueryValueEx(key, "")[0]).parent / "distribution/policies.json")
        except FileNotFoundError:
            pass
    return files


def existing_policy():
    import winreg
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, POLICY, 0, winreg.KEY_READ | view):
                    return True
            except FileNotFoundError:
                pass
    return any(p.is_file() for p in policy_files())


def enable(home):
    import winreg
    marker = home / "firefox-roots-policy.json"
    rt.reject_links(marker)
    if marker.exists() or existing_policy():
        raise rt.NativeError("Existing Firefox policy detected. Ask its administrator to review enterprise roots.")
    print("This adds a Windows CurrentUser Firefox policy for all profiles, including trust of other Windows roots.")
    if not os.sys.stdin.isatty() or input("Type ENABLE to continue: ").strip() != "ENABLE":
        raise rt.NativeError("Firefox policy change declined.")
    if existing_policy():
        raise rt.NativeError("A Firefox policy appeared. No policy was changed.")
    # Record ownership before writing so an interrupted change can be recovered.
    record = {"policy": CERTIFICATES, "value": VALUE, "phase": "pending"}
    rt.write_new(marker, json.dumps(record).encode())
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, CERTIFICATES, 0, winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE) as key:
        try:
            winreg.QueryValueEx(key, VALUE)
        except FileNotFoundError:
            winreg.SetValueEx(key, VALUE, 0, winreg.REG_DWORD, 1)
        else:
            raise rt.NativeError("Firefox policy appeared; its value was preserved.")
    rt.write_json(marker, dict(record, phase="enabled"))
    print("Firefox Windows-root policy enabled. Restart Firefox when convenient.")


def remove(home):
    import winreg
    marker = home / "firefox-roots-policy.json"
    rt.reject_links(marker)
    if not marker.is_file() or json.loads(marker.read_text(encoding="utf-8")) != {
            "policy": CERTIFICATES, "value": VALUE, "phase": "enabled"}:
        raise rt.NativeError("No XACIONA-owned Firefox policy record exists.")
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, CERTIFICATES, 0, winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE)
    except FileNotFoundError:
        raise rt.NativeError("The recorded Firefox policy is missing. Review it with the policy administrator.") from None
    with key:
        if winreg.QueryValueEx(key, VALUE) != (1, winreg.REG_DWORD):
            raise rt.NativeError("The Firefox policy changed. It was preserved.")
        print("Remove only XACIONA's recorded CurrentUser Firefox enterprise-roots value.")
        if not os.sys.stdin.isatty() or input("Type REMOVE to continue: ").strip() != "REMOVE":
            raise rt.NativeError("Firefox policy removal declined.")
        if winreg.QueryValueEx(key, VALUE) != (1, winreg.REG_DWORD):
            raise rt.NativeError("The Firefox policy changed. It was preserved.")
        winreg.DeleteValue(key, VALUE)
    # Remove only empty keys that did not exist before this opt-in.
    for path in (CERTIFICATES, POLICY):
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            subkeys, values, _ = winreg.QueryInfoKey(key)
        if subkeys or values:
            break
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
    marker.unlink()
    print("XACIONA's Firefox policy value was removed.")
