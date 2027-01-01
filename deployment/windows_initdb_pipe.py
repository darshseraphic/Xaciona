"""Bounded, local-only password handoff for Windows initdb."""
import ctypes
from ctypes import wintypes as w
import time


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [("length", w.DWORD), ("descriptor", ctypes.c_void_p), ("inherit", w.BOOL)]


class _Overlapped(ctypes.Structure):
    _fields_ = [("internal", ctypes.c_size_t), ("internal_high", ctypes.c_size_t),
                ("offset", w.DWORD), ("offset_high", w.DWORD), ("event", w.HANDLE)]


class PasswordPipe:
    """Use overlapped I/O so a missing client cannot block handle cleanup."""

    def __init__(self, name, sid):
        self.name = name
        self.handle = None
        self.event = None
        self.kernel = k = ctypes.WinDLL("kernel32", use_last_error=True)
        a = ctypes.WinDLL("advapi32", use_last_error=True)
        a.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
            w.LPCWSTR, w.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
        a.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = w.BOOL
        k.CreateNamedPipeW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.DWORD, w.DWORD,
                                       w.DWORD, w.DWORD, ctypes.POINTER(_SecurityAttributes)]
        k.CreateNamedPipeW.restype = w.HANDLE
        k.CreateEventW.argtypes = [ctypes.c_void_p, w.BOOL, w.BOOL, w.LPCWSTR]
        k.CreateEventW.restype = w.HANDLE
        k.ConnectNamedPipe.argtypes = [w.HANDLE, ctypes.POINTER(_Overlapped)]
        k.WriteFile.argtypes = [w.HANDLE, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD),
                                ctypes.POINTER(_Overlapped)]
        k.GetOverlappedResult.argtypes = [w.HANDLE, ctypes.POINTER(_Overlapped), ctypes.POINTER(w.DWORD), w.BOOL]
        k.CancelIoEx.argtypes = [w.HANDLE, ctypes.POINTER(_Overlapped)]
        k.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
        k.WaitForSingleObject.restype = w.DWORD
        k.ResetEvent.argtypes = [w.HANDLE]
        k.CloseHandle.argtypes = [w.HANDLE]
        k.LocalFree.argtypes = [ctypes.c_void_p]
        descriptor = ctypes.c_void_p()
        # Explicit user SID also works when the token's default owner is Administrators.
        if not a.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                f"D:P(A;;GA;;;{sid})(A;;GA;;;SY)(A;;GA;;;BA)", 1, ctypes.byref(descriptor), None):
            raise OSError("Could not secure the initialization pipe.")
        try:
            attrs = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), descriptor, False)
            # OUTBOUND | FIRST_PIPE_INSTANCE | OVERLAPPED; reject remote clients.
            handle = k.CreateNamedPipeW(name, 0x40000000 | 0x00080000 | 2, 8,
                                       1, 4096, 4096, 0, ctypes.byref(attrs))
            if handle == w.HANDLE(-1).value:
                raise OSError("Could not create the initialization pipe.")
            self.handle = handle
        finally:
            k.LocalFree(descriptor)
        self.event = k.CreateEventW(None, True, False, None)
        if not self.event:
            self.close()
            raise OSError("Could not create the initialization pipe event.")

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None
        if self.event:
            self.kernel.CloseHandle(self.event)
            self.event = None

    def _complete(self, operation, overlapped, process, deadline):
        """Wait for one operation without waiting indefinitely on the client."""
        k = self.kernel
        try:
            while time.monotonic() < deadline and process.poll() is None:
                result = k.WaitForSingleObject(self.event, 100)
                if result == 0:  # WAIT_OBJECT_0
                    count = w.DWORD()
                    if not k.GetOverlappedResult(self.handle, ctypes.byref(overlapped), ctypes.byref(count), False):
                        raise OSError(f"Initialization pipe {operation} failed (Windows error {ctypes.get_last_error()}).")
                    return count.value
                if result != 258:  # WAIT_TIMEOUT
                    raise OSError("Initialization pipe wait failed.")
            if process.poll() is not None:
                raise OSError(f"Private initdb exited before the password handoff completed (exit {process.returncode}).")
            raise TimeoutError("Private initdb password handoff timed out.")
        finally:
            # Cancellation completes before the OVERLAPPED structure or write buffer is freed.
            k.CancelIoEx(self.handle, ctypes.byref(overlapped))
            k.WaitForSingleObject(self.event, 5000)

    def send(self, password, process, deadline):
        k = self.kernel
        ov = _Overlapped(event=self.event)
        if not k.ConnectNamedPipe(self.handle, ctypes.byref(ov)):
            error = ctypes.get_last_error()
            if error == 997:  # ERROR_IO_PENDING
                self._complete("connection", ov, process, deadline)
            elif error != 535:  # ERROR_PIPE_CONNECTED
                raise OSError(f"Initialization pipe connection failed (Windows error {error}).")
        k.ResetEvent(self.event)
        ov = _Overlapped(event=self.event)
        data = (password + "\n").encode("ascii")
        buffer = ctypes.create_string_buffer(data)
        written = w.DWORD()
        if k.WriteFile(self.handle, buffer, len(data), ctypes.byref(written), ctypes.byref(ov)):
            count = written.value
        else:
            error = ctypes.get_last_error()
            if error != 997:
                raise OSError(f"Initialization pipe write failed (Windows error {error}).")
            count = self._complete("write", ov, process, deadline)
        if count != len(data):
            raise OSError("Initialization pipe write was incomplete.")
