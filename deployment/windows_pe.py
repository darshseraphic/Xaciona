"""Inspect PE imports without loading or executing the inspected image."""
from pathlib import Path
import struct


def file_version(path):
    """Read Windows version resources without loading the inspected DLL."""
    import ctypes
    from ctypes import wintypes
    version = ctypes.WinDLL("version", winmode=0x800)
    version.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    version.GetFileVersionInfoSizeW.restype = wintypes.DWORD
    version.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    version.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR,
                                       ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
    unused = wintypes.DWORD()
    size = version.GetFileVersionInfoSizeW(str(path), ctypes.byref(unused))
    if not size:
        return None
    buffer = ctypes.create_string_buffer(size)
    pointer, length = ctypes.c_void_p(), wintypes.UINT()
    if not version.GetFileVersionInfoW(str(path), 0, size, buffer) or not version.VerQueryValueW(
            buffer, "\\", ctypes.byref(pointer), ctypes.byref(length)) or length.value < 52:
        return None
    words = ctypes.cast(pointer, ctypes.POINTER(wintypes.DWORD * 13)).contents
    if words[0] != 0xFEEF04BD:
        return None
    return ".".join(map(str, (words[2] >> 16, words[2] & 65535, words[3] >> 16, words[3] & 65535)))


def image_imports(path):
    data = Path(path).read_bytes()

    def unpack(fmt, offset):
        if offset < 0 or offset + struct.calcsize(fmt) > len(data):
            raise ValueError("Truncated PE image")
        return struct.unpack_from(fmt, data, offset)

    if data[:2] != b"MZ":
        raise ValueError("Invalid DOS header")
    pe, = unpack("<I", 0x3c)
    if data[pe:pe + 4] != b"PE\0\0":
        raise ValueError("Invalid PE header")
    machine, sections = unpack("<HH", pe + 4)
    opt_size, = unpack("<H", pe + 20)
    opt = pe + 24
    magic, = unpack("<H", opt)
    if magic not in (0x10b, 0x20b):
        raise ValueError("Unsupported PE optional header")
    directory = opt + (112 if magic == 0x20b else 96)
    if directory + 16 > opt + opt_size:
        raise ValueError("Missing PE import directory")
    import_rva, import_size = unpack("<II", directory + 8)
    headers_size, = unpack("<I", opt + 60)
    ranges = []
    for i in range(sections):
        section = opt + opt_size + i * 40
        virtual_size, rva, raw_size, raw_offset = unpack("<IIII", section + 8)
        ranges.append((rva, max(virtual_size, raw_size), raw_offset, raw_size))

    def offset(rva):
        if rva < headers_size and rva < len(data):
            return rva
        for start, size, raw, length in ranges:
            if start <= rva < start + size and rva - start < length:
                pos = raw + rva - start
                if pos < len(data):
                    return pos
        raise ValueError("Invalid PE RVA")

    def import_name(rva):
        start = offset(rva)
        end = data.find(b"\0", start, min(start + 260, len(data)))
        if end < 0:
            raise ValueError("Invalid PE import name")
        name = data[start:end].decode("ascii").lower()
        if not name or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789._-" for c in name):
            raise ValueError("Invalid PE import name")
        return name

    names = []
    if import_rva:
        if import_size < 20:
            raise ValueError("Invalid PE import directory")
        for i in range(min(import_size // 20, 4096)):
            descriptor = unpack("<IIIII", offset(import_rva + i * 20))
            if not any(descriptor):
                break
            names.append(import_name(descriptor[3]))
        else:
            raise ValueError("Unterminated PE import directory")
    delayed = []
    # Delay-load descriptors are separate from the ordinary import table. Older
    # images can encode virtual addresses instead of RVAs in these descriptors.
    count, = unpack("<I", opt + (108 if magic == 0x20b else 92))
    if count > 13 and directory + 14 * 8 <= opt + opt_size:
        delay_rva, delay_size = unpack("<II", directory + 13 * 8)
        if delay_rva:
            if delay_size < 32:
                raise ValueError("Invalid PE delay import directory")
            image_base, = unpack("<Q" if magic == 0x20b else "<I",
                                 opt + (24 if magic == 0x20b else 28))
            for i in range(min(delay_size // 32, 4096)):
                descriptor = unpack("<IIIIIIII", offset(delay_rva + i * 32))
                if not any(descriptor):
                    break
                attributes, name = descriptor[:2]
                if attributes & ~1:
                    raise ValueError("Invalid PE delay import attributes")
                delayed.append(import_name(name if attributes & 1 else name - image_base))
            else:
                raise ValueError("Unterminated PE delay import directory")
    return machine, names, delayed


def imports(path):
    """Return ordinary imports for callers that only need the static table."""
    machine, ordinary, _ = image_imports(path)
    return machine, ordinary


def dependency_report(binary_dir, system_dir, library_dir=None, windows_dir=None):
    """Resolve imports using app-dir, Windows directories, then private PATH order."""
    binary_dir, system_dir = Path(binary_dir), Path(system_dir)
    library_dir = Path(library_dir) if library_dir is not None else None
    windows_dir = Path(windows_dir) if windows_dir is not None else None
    roots = ("initdb.exe", "postgres.exe", "pg_ctl.exe", "pg_controldata.exe", "libpq.dll")
    pending = list(roots)
    seen, missing, invalid, imports_by_file, delay_by_file = set(), set(), set(), {}, {}
    while pending:
        name = pending.pop().lower()
        if name in seen:
            continue
        seen.add(name)
        if name.startswith(("api-ms-win-", "ext-ms-win-")):
            continue
        # For a normal unpackaged process, the application directory, System32,
        # and Windows directory precede PATH. runtime/lib is modeled last because
        # pg_environment adds it as a private PATH entry.
        system_candidates = (system_dir, *((windows_dir,) if windows_dir is not None else ()))
        candidates = (binary_dir / name, *(directory / name for directory in system_candidates),
                      *((library_dir / name,) if library_dir is not None else ()))
        path = next((candidate for candidate in candidates if candidate.is_file()), None)
        if path is None:
            missing.add(name)
            continue
        if path.parent in system_candidates:
            if name in ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll"):
                try:
                    if imports(path)[0] != 0x8664:
                        invalid.add(name + " (not x64)")
                except (ValueError, OSError, UnicodeError):
                    invalid.add(name + " (invalid PE)")
            continue
        try:
            machine, dependencies, delayed = image_imports(path)
            if machine != 0x8664:
                invalid.add(name + " (not x64)")
                continue
        except (ValueError, OSError, UnicodeError):
            invalid.add(name + " (invalid PE)")
            continue
        imports_by_file[name] = dependencies
        if delayed:
            delay_by_file[name] = delayed
        pending.extend(dependencies + delayed)
    return {"imports": imports_by_file, "delay_imports": delay_by_file,
            "missing": sorted(missing), "invalid": sorted(invalid)}
