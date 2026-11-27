"""Platform seam for the Windows port.

Every OS-specific decision LocalCode makes goes through this package, so the
macOS behaviour stays exactly as it was and Windows support is one import away
instead of a ``platform.system()`` branch repeated in 15 modules.

  state    where LocalCode keeps its state: ``%LOCALAPPDATA%\\LocalCode`` on
           Windows, ``~/.localcode`` and ``~/.local/share/...`` on macOS/Linux
  sysinfo  RAM / CPU / GPU / inference-backend detection

The package deliberately holds no LocalCode imports of its own, so any module
(including ``paths`` and ``config``) can import it without cycles.
"""
from __future__ import annotations

import os

from . import state, sysinfo

__all__ = ["state", "sysinfo", "exe_name", "is_windows"]


def is_windows() -> bool:
    """True on Windows, without importing ``platform`` (cheap and patchable)."""
    return os.name == "nt"


def exe_name(name: str) -> str:
    """``llama-server`` on POSIX, ``llama-server.exe`` on Windows.

    Windows resolves executables through ``PATHEXT``; a path built with an
    implicit ``.exe`` fails ``Path.is_file()`` and looks like a broken install.
    """
    return f"{name}.exe" if is_windows() else name
