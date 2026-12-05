"""Read Windows launch permissions; never change, duplicate or replace a token."""
import os

def _process_security_info() -> tuple[bool | None, int | None]:
    if os.name != "nt":
        return False, None
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi.OpenProcessToken.restype = wintypes.BOOL
    advapi.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                          wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    advapi.GetTokenInformation.restype = wintypes.BOOL
    advapi.IsValidSid.argtypes = [ctypes.c_void_p]
    advapi.IsValidSid.restype = wintypes.BOOL
    advapi.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
    advapi.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
    advapi.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    advapi.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)
    token = wintypes.HANDLE()
    try:
        if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x8, ctypes.byref(token)):
            return None, None
        elevation = wintypes.DWORD()
        size = wintypes.DWORD()
        if not advapi.GetTokenInformation(token, 20, ctypes.byref(elevation),
                                         ctypes.sizeof(elevation), ctypes.byref(size)):
            return None, None
        if size.value != ctypes.sizeof(elevation):
            return None, None
        elevated = bool(elevation.value)
        needed = wintypes.DWORD()
        advapi.GetTokenInformation(token, 25, None, 0, ctypes.byref(needed))
        if not ctypes.sizeof(ctypes.c_void_p) <= needed.value <= 65536:
            return elevated, None
        storage = ctypes.create_string_buffer(needed.value)
        if not advapi.GetTokenInformation(token, 25, storage, len(storage), ctypes.byref(needed)):
            return elevated, None
        sid = ctypes.cast(storage, ctypes.POINTER(ctypes.c_void_p))[0]
        if not sid or not advapi.IsValidSid(sid):
            return elevated, None
        count = advapi.GetSidSubAuthorityCount(sid)[0]
        if not count:
            return elevated, None
        return elevated, advapi.GetSidSubAuthority(sid, count - 1)[0]
    except OSError:
        return None, None
    finally:
        if token:
            kernel.CloseHandle(token)

def current_process_elevated() -> bool | None:
    return _process_security_info()[0]

def current_process_integrity_rid() -> int | None:
    return _process_security_info()[1]
