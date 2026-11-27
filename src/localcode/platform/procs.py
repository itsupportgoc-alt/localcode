"""Process liveness, per platform.

The supervisor's launcher watchdog used ``os.getppid()``. That is reliable on
POSIX but not on Windows, where the reported parent id can be a shell or a
process that has already gone; the watchdog then shuts the model server down
the instant it starts. Windows checks the launcher PID directly with
``OpenProcess`` + ``WaitForSingleObject`` instead.
"""
from __future__ import annotations

import os


def process_alive(pid: int) -> bool:
    """True while ``pid`` is a running process this user can observe."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        SYNCHRONIZE = 0x00100000
        WAIT_TIMEOUT = 0x00000102
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(SYNCHRONIZE, False, int(pid))
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(handle, 0) == WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
