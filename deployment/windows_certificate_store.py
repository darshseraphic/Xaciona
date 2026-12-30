"""Exact-DER operations on the Windows CurrentUser Root physical store.

Run as a bounded helper process. The caller obtains consent before changes.
"""
import ctypes
import os
from pathlib import Path
import sys


def operate(action, path):
    if os.name != "nt" or action not in ("check", "add", "remove"):
        return 1
    from ctypes import wintypes as w

    class CertificateContext(ctypes.Structure):
        _fields_ = [("encoding", w.DWORD), ("encoded", ctypes.POINTER(ctypes.c_ubyte)),
                    ("size", w.DWORD), ("info", ctypes.c_void_p), ("store", ctypes.c_void_p)]

    context = ctypes.POINTER(CertificateContext)
    api = ctypes.WinDLL("crypt32", use_last_error=True)
    api.CertOpenStore.argtypes = [ctypes.c_void_p, w.DWORD, ctypes.c_void_p, w.DWORD, ctypes.c_void_p]
    api.CertOpenStore.restype = ctypes.c_void_p
    api.CertEnumCertificatesInStore.argtypes = [ctypes.c_void_p, context]
    api.CertEnumCertificatesInStore.restype = context
    api.CertFreeCertificateContext.argtypes = [context]
    api.CertDeleteCertificateFromStore.argtypes = [context]
    api.CertAddEncodedCertificateToStore.argtypes = [ctypes.c_void_p, w.DWORD, ctypes.c_void_p,
                                                     w.DWORD, w.DWORD, ctypes.c_void_p]
    api.CertCloseStore.argtypes = [ctypes.c_void_p, w.DWORD]
    raw = Path(path).read_bytes()
    if not raw or len(raw) > 65536:
        return 1
    # SYSTEM_REGISTRY_W opens the physical user store, excluding machine roots.
    flags = 0x00010000  # CURRENT_USER
    if action != "add":
        flags |= 0x4000  # OPEN_EXISTING
    if action == "check":
        flags |= 0x8000  # READONLY
    name = ctypes.c_wchar_p("Root")
    store = api.CertOpenStore(ctypes.c_void_p(13), 0, None, flags, ctypes.cast(name, ctypes.c_void_p))
    if not store:
        if action != "add" and ctypes.get_last_error() == 2:  # physical user store does not exist
            return 2 if action == "check" else 0
        return 1
    current = None
    try:
        while True:
            ctypes.set_last_error(0)
            current = api.CertEnumCertificatesInStore(store, current)
            if not current:
                error = ctypes.get_last_error() & 0xffffffff
                if error not in (0, 18, 0x80092004):  # end of enumeration
                    return 1
                break
            cert = current.contents
            if cert.size == len(raw) and ctypes.string_at(cert.encoded, cert.size) == raw:
                if action == "remove":
                    ok = api.CertDeleteCertificateFromStore(current)
                    current = None  # deletion consumes the context, including on failure
                    return 0 if ok else 1
                return 0
        if action == "check":
            return 2
        if action == "remove":
            return 0
        buffer = ctypes.create_string_buffer(raw)
        return 0 if api.CertAddEncodedCertificateToStore(store, 1, buffer, len(raw), 1, None) else 1
    finally:
        if current:
            api.CertFreeCertificateContext(current)
        api.CertCloseStore(store, 0)


if __name__ == "__main__":
    try:
        result = operate(sys.argv[1], sys.argv[2]) if len(sys.argv) == 3 else 1
    except (OSError, ValueError):
        result = 1
    raise SystemExit(result)
