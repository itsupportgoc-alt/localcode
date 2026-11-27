"""RAM / CPU / GPU / inference-backend detection, per platform.

This module exists so that every "how much memory does this machine have" and
"can it run Vulkan" question has exactly one answer. Before it, the RAM probe
was duplicated in ``models_catalog._system_ram_gb`` and
``runtime.LocalCodeRuntimeGateway._system_ram_gb``, both of which shelled
``/usr/sbin/sysctl hw.memsize`` and silently fell back to 16 GB on Windows --
a wrong number that then drove model recommendations and the context ladder.

macOS behaviour is preserved exactly: the same ``sysctl`` call, the same
integer GiB result and the same conservative 16 GB fallback. Windows adds
``GlobalMemoryStatusEx``; Linux keeps ``/proc/meminfo``.

Nothing here imports the rest of LocalCode, so it is safe to use from
``paths``/``config`` and from tests without a server or model.
"""
from __future__ import annotations

import ctypes
import os
import platform as _platform
import struct
import subprocess
from dataclasses import dataclass
from functools import lru_cache

#: Same conservative default the macOS-only code used when a probe failed.
FALLBACK_RAM_GB = 16

#: CREATE_NO_WINDOW: never flash a console window from a GUI/agent process.
_CREATE_NO_WINDOW = 0x08000000


@dataclass(frozen=True)
class CpuInfo:
    """Logical CPU count plus the best-effort marketing name."""

    model: str
    count: int
    physical: int | None = None


@dataclass(frozen=True)
class GpuInfo:
    """A display adapter, as far as we can identify it without a driver API.

    ``vram_gb`` is ``None`` for integrated GPUs on purpose: their memory is
    system RAM, and Windows/WMI report it unreliably. Treating shared memory as
    free VRAM is how a 16 GB machine ends up told to load a 12 GB model.
    """

    name: str
    vendor: str
    integrated: bool
    vram_gb: float | None = None


@dataclass(frozen=True)
class MemoryInfo:
    """Physical RAM plus the Windows commit numbers the pressure logic needs."""

    total_gb: int
    available_gb: float | None
    commit_used_gb: float | None


def system() -> str:
    """``Windows`` / ``Darwin`` / ``Linux``."""
    return _platform.system()


def is_windows() -> bool:
    return os.name == "nt"


def _gb(byte_count: int | None) -> float | None:
    if byte_count is None:
        return None
    return round(byte_count / (1024 ** 3), 2)


# ── RAM ──────────────────────────────────────────────────────────────────────

class _MEMORYSTATUSEX(ctypes.Structure):
    """Win32 ``MEMORYSTATUSEX`` (``GlobalMemoryStatusEx``)."""

    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def _windows_memory_bytes() -> tuple[int, int, int] | None:
    """(total physical, available physical, committed) bytes, or None."""
    if not is_windows():
        return None
    try:
        status = _MEMORYSTATUSEX()
        status.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        committed = max(0, int(status.ullTotalPageFile) - int(status.ullAvailPageFile))
        return int(status.ullTotalPhys), int(status.ullAvailPhys), committed
    except (OSError, AttributeError, ValueError):
        return None


def _sysctl(name: str) -> str:
    """Read one ``sysctl -n`` value on Darwin; empty string on any failure.

    Identical to the call the original code made inline, so macOS numbers do
    not shift by a byte.
    """
    try:
        return subprocess.run(
            ["/usr/sbin/sysctl", "-n", name],
            capture_output=True, text=True, timeout=2, check=False,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


@lru_cache(maxsize=1)
def _memory_status() -> tuple[int | None, int | None, int | None]:
    """(total, available, committed) bytes. Cached: RAM does not change."""
    if is_windows():
        probe = _windows_memory_bytes()
        if probe is not None:
            return probe
        return None, None, None
    try:
        if _platform.system() == "Darwin":
            raw = _sysctl("hw.memsize")
            return (int(raw) if raw else None), None, None
        total = available = None
        with open("/proc/meminfo", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("MemTotal:"):
                    total = int(line.split()[1]) * 1024
                elif line.startswith("MemAvailable:"):
                    available = int(line.split()[1]) * 1024
            return total, available, None
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None, None, None


def memory_info() -> MemoryInfo:
    """Total RAM in whole GiB, with Windows' available/commit numbers."""
    total, available, committed = _memory_status()
    return MemoryInfo(
        total_gb=max(1, int((total or 0) // (1024 ** 3))) if total else FALLBACK_RAM_GB,
        available_gb=_gb(available),
        commit_used_gb=_gb(committed),
    )


def physical_ram_gb() -> int:
    """Physical RAM in GiB. Never raises; falls back to 16 like the original."""
    return memory_info().total_gb


# ── CPU ──────────────────────────────────────────────────────────────────────

def _windows_cpu_name() -> str:
    """Marketing name from the registry (fast, no child process, no WMI)."""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
        ) as key:
            return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
    except (OSError, ImportError, ValueError):
        return ""


@lru_cache(maxsize=1)
def cpu_info() -> CpuInfo:
    """Logical core count and the CPU's name.

    ``physical`` stays ``None``: counting physical cores needs WMI or CPUID,
    and the only consumer (thread sizing) uses logical cores on Windows today.
    """
    model = ""
    try:
        if is_windows():
            model = _windows_cpu_name()
        elif _platform.system() == "Darwin":
            model = _sysctl("machdep.cpu.brand_string")
    except Exception:  # noqa: BLE001 - detection must never break startup
        model = ""
    return CpuInfo(model=model, count=os.cpu_count() or 1)


# ── GPU ──────────────────────────────────────────────────────────────────────

class _DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("DeviceName", ctypes.c_wchar * 32),
        ("DeviceString", ctypes.c_wchar * 128),
        ("StateFlags", ctypes.c_ulong),
        ("DeviceID", ctypes.c_wchar * 128),
        ("DeviceKey", ctypes.c_wchar * 128),
    ]


_DISPLAY_DEVICE_ATTACHED_TO_DESKTOP = 0x00000001

_INTEGRATED_HINTS = (
    "radeon(tm) graphics", "radeon graphics", "vega", "apu",
    "intel(r) uhd", "intel(r) hd", "iris", "hd graphics",
    "integrated", "microsoft basic display",
)


def _windows_adapter_names() -> tuple[str, ...]:
    """Display adapter names via ``EnumDisplayDevicesW`` (no PowerShell).

    Enumeration is cheap and synchronous; the alternative (``Get-CimInstance
    Win32_VideoController``) costs ~0.5 s of PowerShell startup on every
    ``localcode doctor``. WMI is still the place to get VRAM in a later
    milestone, but the name list is what backend detection needs.
    """
    if not is_windows():
        return ()
    try:
        user32 = ctypes.windll.user32
        names: list[str] = []
        attached: list[str] = []
        for index in range(16):
            device = _DISPLAY_DEVICEW()
            device.cb = ctypes.sizeof(_DISPLAY_DEVICEW)
            if not user32.EnumDisplayDevicesW(None, index, ctypes.byref(device), 0):
                break
            name = (device.DeviceString or "").strip()
            if not name:
                continue
            names.append(name)
            if device.StateFlags & _DISPLAY_DEVICE_ATTACHED_TO_DESKTOP:
                attached.append(name)
        chosen = attached or names
        return tuple(dict.fromkeys(chosen))
    except (AttributeError, OSError, ValueError):
        return ()


def classify_gpu(name: str) -> GpuInfo:
    """Pure classifier: vendor + integrated flag from an adapter name."""
    lowered = name.lower()
    if "nvidia" in lowered or "geforce" in lowered or "quadro" in lowered:
        vendor = "nvidia"
    elif "amd" in lowered or "radeon" in lowered or "ati " in lowered:
        vendor = "amd"
    elif "intel" in lowered:
        vendor = "intel"
    elif "apple" in lowered:
        vendor = "apple"
    elif "microsoft" in lowered:
        vendor = "microsoft"
    else:
        vendor = "unknown"
    integrated = any(hint in lowered for hint in _INTEGRATED_HINTS)
    return GpuInfo(name=name, vendor=vendor, integrated=integrated, vram_gb=None)


@lru_cache(maxsize=1)
def gpus() -> tuple[GpuInfo, ...]:
    """Adapters on this machine. Empty on platforms without a probe yet."""
    return tuple(classify_gpu(name) for name in _windows_adapter_names())


@lru_cache(maxsize=1)
def vulkan_available() -> bool:
    """Whether the Vulkan loader is installed (a llama.cpp Vulkan build needs it).

    Presence of ``vulkan-1.dll`` is necessary, not sufficient: the Radeon driver
    can load but fail an actual device/queue creation. Milestone M2 answers that
    with a real load+generate; nothing here promises acceleration.
    """
    if not is_windows():
        return False
    try:
        ctypes.WinDLL("vulkan-1.dll")
        return True
    except (OSError, AttributeError):
        return False


def inference_backends() -> tuple[str, ...]:
    """Backends this build may offer, most reliable first. CPU is mandatory."""
    backends = ["cpu"]
    if vulkan_available() and gpus():
        backends.append("vulkan")
    return tuple(backends)


def python_is_64bit() -> bool:
    return struct.calcsize("P") * 8 == 64
