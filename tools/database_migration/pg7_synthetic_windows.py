"""Read-only Windows DACL evidence and DPAPI protection for fresh synthetic files."""
from __future__ import annotations

import ctypes
from ctypes import wintypes as w
from pathlib import Path


def _windows_api():
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    adv.GetNamedSecurityInfoW.argtypes = [w.LPWSTR, w.DWORD, w.DWORD, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    adv.GetNamedSecurityInfoW.restype = w.DWORD
    adv.GetAce.argtypes = [ctypes.c_void_p, w.DWORD, ctypes.POINTER(ctypes.c_void_p)]
    adv.GetAce.restype = w.BOOL
    adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(w.LPWSTR)]
    adv.ConvertSidToStringSidW.restype = w.BOOL
    adv.LookupAccountSidW.argtypes = [w.LPCWSTR, ctypes.c_void_p, w.LPWSTR, ctypes.POINTER(w.DWORD),
                                     w.LPWSTR, ctypes.POINTER(w.DWORD), ctypes.POINTER(w.DWORD)]
    adv.LookupAccountSidW.restype = w.BOOL
    adv.GetSecurityDescriptorControl.argtypes = [ctypes.c_void_p, ctypes.POINTER(w.WORD), ctypes.POINTER(w.DWORD)]
    adv.GetSecurityDescriptorControl.restype = w.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    return adv, kernel


def _sid_text(adv, kernel, sid) -> str:
    value = w.LPWSTR()
    if not adv.ConvertSidToStringSidW(sid, ctypes.byref(value)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return value.value
    finally:
        kernel.LocalFree(ctypes.cast(value, ctypes.c_void_p))


def _current_sid(adv, kernel) -> str:
    kernel.GetCurrentProcess.restype = w.HANDLE
    adv.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)]
    adv.GetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)]
    token, size = w.HANDLE(), w.DWORD()
    if not adv.OpenProcessToken(kernel.GetCurrentProcess(), 8, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        adv.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))
        buf = ctypes.create_string_buffer(size.value)
        if not adv.GetTokenInformation(token, 1, buf, size, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        return _sid_text(adv, kernel, ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0])
    finally:
        kernel.CloseHandle(token)


def assess(paths: dict[str, Path], *, allow_sandbox_read: bool = True) -> dict:
    """Inspect existing DACLs without changing them. Sandbox read access is synthetic-only."""
    adv, kernel = _windows_api()
    allowed = {_current_sid(adv, kernel), "S-1-5-18", "S-1-5-32-544"}
    results = {}
    for label, path in paths.items():
        owner, dacl, sd = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        code = adv.GetNamedSecurityInfoW(str(path), 1, 5, ctypes.byref(owner), None, ctypes.byref(dacl), None, ctypes.byref(sd))
        if code:
            raise ctypes.WinError(code)
        try:
            owner_is_trusted = bool(owner.value) and _sid_text(adv, kernel, owner) in allowed
            control, revision = w.WORD(), w.DWORD()
            if not adv.GetSecurityDescriptorControl(sd, ctypes.byref(control), ctypes.byref(revision)):
                raise ctypes.WinError(ctypes.get_last_error())
            if not dacl.value:
                raise ValueError("Null DACL is not permitted")
            header = ctypes.string_at(dacl, 8)
            count = int.from_bytes(header[4:6], "little")
            unexpected = 0
            for index in range(count):
                ace = ctypes.c_void_p()
                if not adv.GetAce(dacl, index, ctypes.byref(ace)):
                    raise ctypes.WinError(ctypes.get_last_error())
                raw = ctypes.string_at(ace, 8)
                if raw[0] == 1:  # deny ACE
                    continue
                if raw[0] != 0:  # unknown allow or conditional ACE
                    unexpected += 1
                    continue
                mask = int.from_bytes(raw[4:8], "little")
                sid = ctypes.c_void_p(ace.value + 8)
                sid_text = _sid_text(adv, kernel, sid)
                if sid_text in allowed or (sid_text == "S-1-3-4" and owner_is_trusted):
                    continue
                name, domain = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(256)
                n, d, use = w.DWORD(256), w.DWORD(256), w.DWORD()
                known = adv.LookupAccountSidW(None, sid, name, ctypes.byref(n), domain, ctypes.byref(d), ctypes.byref(use))
                write_mask = 0x40000000 | 0x000D0116
                if allow_sandbox_read and known and name.value == "CodexSandboxUsers" and not mask & write_mask:
                    continue
                unexpected += 1
            results[label] = {"exists": True, "reparse_point": bool(path.lstat().st_file_attributes & 0x400),
                              "acl_protected": bool(control.value & 0x1000), "unexpected_allow_count": unexpected}
        finally:
            kernel.LocalFree(sd)
    return results


def protect_new_credential(path: Path, password: str) -> None:
    """Store a new synthetic credential with current-user Windows DPAPI."""
    class Blob(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("data", ctypes.POINTER(ctypes.c_byte))]

    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt.CryptProtectData.argtypes = [ctypes.POINTER(Blob), w.LPCWSTR, ctypes.c_void_p,
                                      ctypes.c_void_p, ctypes.c_void_p, w.DWORD, ctypes.POINTER(Blob)]
    crypt.CryptProtectData.restype = w.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    raw = password.encode("utf-8")
    buffer = (ctypes.c_byte * len(raw)).from_buffer_copy(raw)
    source, dest = Blob(len(raw), buffer), Blob()
    if not crypt.CryptProtectData(ctypes.byref(source), "XACIONA synthetic rehearsal", None, None, None, 1, ctypes.byref(dest)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        with path.open("xb") as stream:
            stream.write(ctypes.string_at(dest.data, dest.size))
    finally:
        kernel.LocalFree(ctypes.cast(dest.data, ctypes.c_void_p))
