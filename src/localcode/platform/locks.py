"""Per-user single-instance locks, per platform.

The original code used ``fcntl.flock`` directly. POSIX keeps exactly that
syscall; Windows has no ``fcntl``, so the same exclusive, non-blocking lease is
taken with ``msvcrt.locking`` on the same lock file. Both return a handle the
caller keeps open (closing it releases the lease) or ``None`` when another
process already holds it.

Windows note: Python file handles are non-inheritable by default, so a child
process does not inherit the lease the way a POSIX file descriptor can. A
crashed supervisor therefore releases the lock on Windows; the model process
itself is stopped by the process guard, which is unchanged.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import IO


def acquire_user_lock(path: Path) -> IO[str] | None:
    """Take an exclusive non-blocking lease on ``path``, or return ``None``."""
    handle = path.open("a+")
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def release_user_lock(handle: IO[str] | None) -> None:
    """Release a lease returned by :func:`acquire_user_lock`."""
    if handle is None:
        return
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        handle.close()
