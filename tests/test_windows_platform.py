"""Windows port tests — milestone M0/M1.

Coverage:
  * the ``localcode.platform.state`` path contract for Windows **and** the
    unchanged macOS layout, in one run, on this machine
  * Windows RAM/CPU/GPU/backend detection against the live PC
  * the launch gate (``diagnostics.platform_problem``) for Windows, Linux and
    macOS, including the macOS messages the original release returned
  * the launcher's binary resolution (``localcode-ui`` vs ``localcode-ui.exe``)

The macOS branch tests inject ``plat``/``system`` arguments instead of needing a
Mac, so a Windows-only change cannot silently break the platform the original
project supports.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from localcode import diagnostics, models_catalog, ui
from localcode.platform import exe_name, state, sysinfo

IS_WINDOWS = sys.platform == "win32"
requires_windows = pytest.mark.skipif(not IS_WINDOWS, reason="reads this Windows PC's hardware")


# ── State paths: Windows ─────────────────────────────────────────────────────

def test_state_dir_windows_uses_localappdata(tmp_path: Path) -> None:
    env = {"LOCALAPPDATA": str(tmp_path)}
    assert state.state_dir("win32", env) == tmp_path / "LocalCode"


def test_process_alive_tracks_a_child_process() -> None:
    import subprocess

    from localcode.platform import procs

    assert procs.process_alive(os.getpid()) is True
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    assert procs.process_alive(child.pid) is False


def test_user_lock_is_exclusive_and_releases(tmp_path: Path) -> None:
    from localcode.platform import locks

    path = tmp_path / "supervisor.lock"
    first = locks.acquire_user_lock(path)
    assert first is not None
    assert locks.acquire_user_lock(path) is None
    locks.release_user_lock(first)
    again = locks.acquire_user_lock(path)
    assert again is not None
    locks.release_user_lock(again)


def test_lookup_cache_path_windows_is_inside_run_dir(tmp_path: Path) -> None:
    env = {"LOCALAPPDATA": str(tmp_path)}
    assert state.lookup_cache_path("win32", env) == (
        tmp_path / "LocalCode" / "run" / "localcode-lookup.bin"
    )


def test_lookup_cache_path_macos_keeps_the_original_tmp_file() -> None:
    assert state.lookup_cache_path("darwin", {}) == Path("/tmp/localcode-lookup.bin")
    assert state.lookup_cache_path("linux", {}) == Path("/tmp/localcode-lookup.bin")


def test_state_dir_windows_without_localappdata_falls_back_to_profile() -> None:
    expected = Path.home() / "AppData" / "Local" / "LocalCode"
    assert state.state_dir("win32", {}) == expected


def test_config_dir_windows_is_beside_state(tmp_path: Path) -> None:
    env = {"LOCALAPPDATA": str(tmp_path)}
    assert state.config_dir("win32", env) == tmp_path / "LocalCode"


def test_models_dir_windows_is_under_localappdata(tmp_path: Path) -> None:
    env = {"LOCALAPPDATA": str(tmp_path)}
    assert state.models_dir("win32", env) == tmp_path / "LocalCode" / "models"


def test_run_dir_windows_is_under_localappdata(tmp_path: Path) -> None:
    env = {"LOCALAPPDATA": str(tmp_path)}
    assert state.run_dir("win32", env) == tmp_path / "LocalCode" / "run"


def test_bin_dir_and_lock_dir_windows(tmp_path: Path) -> None:
    env = {"LOCALAPPDATA": str(tmp_path)}
    assert state.bin_dir("win32", env) == tmp_path / "LocalCode"
    assert state.lock_dir("win32", env) == tmp_path / "LocalCode"


def test_windows_overrides_win(tmp_path: Path) -> None:
    env = {
        "LOCALAPPDATA": str(tmp_path / "ignored"),
        "LOCALCODE_STATE_DIR": str(tmp_path / "state"),
        "LOCALCODE_MODEL_DIR": str(tmp_path / "ggufs"),
        "LOCALCODE_AGENT_RUN_DIR": str(tmp_path / "run"),
    }
    assert state.state_dir("win32", env) == tmp_path / "state"
    assert state.models_dir("win32", env) == tmp_path / "ggufs"
    assert state.run_dir("win32", env) == tmp_path / "run"


# ── State paths: macOS must not move ─────────────────────────────────────────

def test_state_dir_macos_unchanged() -> None:
    assert state.state_dir("darwin", {}) == Path.home() / ".localcode"
    assert state.config_dir("darwin", {}) == Path.home() / ".localcode"


def test_models_dir_macos_unchanged() -> None:
    assert state.models_dir("darwin", {}) == Path.home() / ".local" / "share" / "localcode" / "models"


def test_run_dir_macos_unchanged() -> None:
    assert state.run_dir("darwin", {}) == (
        Path.home() / ".local" / "share" / "localcode-agent" / "run"
    )


def test_bin_and_lock_dir_macos_unchanged() -> None:
    assert state.bin_dir("darwin", {}) == Path.home() / ".local" / "share" / "localcode"
    assert state.lock_dir("darwin", {}) == Path.home() / ".local" / "share" / "localcode-agent"


def test_linux_uses_xdg_style_defaults() -> None:
    assert state.state_dir("linux", {}) == Path.home() / ".localcode"
    assert state.models_dir("linux", {}) == Path.home() / ".local" / "share" / "localcode" / "models"


# ── Live platform wiring on this PC ─────────────────────────────────────────

def test_default_model_dir_follows_platform_state() -> None:
    assert models_catalog.DEFAULT_MODEL_DIR == state.models_dir()


@requires_windows
def test_paths_global_state_dir_points_at_localappdata() -> None:
    from localcode import paths

    assert paths.GLOBAL_STATE_DIR == state.state_dir()
    assert paths.global_state_dir() == state.state_dir()


@requires_windows
def test_config_path_uses_localappdata(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from localcode import config

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("LOCALCODE_HOME", raising=False)
    monkeypatch.delenv("LOCALCODE_CONFIG_DIR", raising=False)
    assert config.get_config_path() == tmp_path / "LocalCode" / "config.toml"


def test_config_path_honours_localcode_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from localcode import config

    monkeypatch.setenv("LOCALCODE_HOME", str(tmp_path / "home"))
    assert config.get_config_path() == tmp_path / "home" / "config.toml"
    assert config.get_home_dir() == tmp_path / "home"


# ── Hardware detection ──────────────────────────────────────────────────────

def test_physical_ram_is_plausible_everywhere() -> None:
    ram = sysinfo.physical_ram_gb()
    assert isinstance(ram, int)
    assert 1 <= ram <= 4096


@requires_windows
def test_windows_ram_matches_memory_status() -> None:
    info = sysinfo.memory_info()
    assert info.total_gb == sysinfo.physical_ram_gb()
    assert info.total_gb >= 8
    assert info.available_gb is None or info.available_gb > 0
    assert info.commit_used_gb is None or info.commit_used_gb > 0


@requires_windows
def test_windows_cpu_detection() -> None:
    info = sysinfo.cpu_info()
    assert info.count >= 1
    assert info.model, "registry ProcessorNameString should identify the CPU"


@requires_windows
def test_windows_gpu_detection_does_not_raise() -> None:
    adapters = sysinfo.gpus()
    assert isinstance(adapters, tuple)
    for adapter in adapters:
        assert adapter.name
        assert adapter.vendor in {"amd", "intel", "nvidia", "apple", "microsoft", "unknown"}


def test_gpu_classifier_marks_integrated_radeon() -> None:
    gpu = sysinfo.classify_gpu("AMD Radeon(TM) Graphics")
    assert gpu.vendor == "amd"
    assert gpu.integrated is True
    assert gpu.vram_gb is None  # shared memory is not free VRAM


def test_gpu_classifier_discrete_nvidia() -> None:
    gpu = sysinfo.classify_gpu("NVIDIA GeForce RTX 4090")
    assert gpu.vendor == "nvidia"
    assert gpu.integrated is False


def test_vulkan_probe_returns_bool() -> None:
    assert isinstance(sysinfo.vulkan_available(), bool)


def test_inference_backends_always_include_cpu() -> None:
    backends = sysinfo.inference_backends()
    assert backends[0] == "cpu"
    assert set(backends) <= {"cpu", "vulkan"}


def test_python_bitness_matches_runtime() -> None:
    assert sysinfo.python_is_64bit() == (sys.maxsize > 2 ** 32)


# ── Launch gate ─────────────────────────────────────────────────────────────

def test_platform_problem_windows_supported() -> None:
    assert diagnostics.platform_problem(system="Windows", machine="AMD64") is None
    assert diagnostics.platform_problem(system="Windows", machine="x86_64") is None


def test_platform_problem_linux_is_supported() -> None:
    assert diagnostics.platform_problem(
        system="Linux", machine="x86_64", libc=("glibc", "2.35")
    ) is None
    assert diagnostics.platform_problem(
        system="Linux", machine="aarch64", libc=("glibc", "2.39")
    ) is None
    # musl and friends report no version; that alone is not a reason to refuse.
    assert diagnostics.platform_problem(
        system="Linux", machine="x86_64", libc=("", "")
    ) is None
    assert diagnostics.platform_problem(
        system="Linux", machine="AMD64", libc=("glibc", "2.31")
    ) is None


def test_platform_problem_linux_old_glibc() -> None:
    message = diagnostics.platform_problem(
        system="Linux", machine="x86_64", libc=("glibc", "2.17")
    )
    assert message is not None and "glibc 2.17" in message


def test_platform_problem_linux_unsupported_arch() -> None:
    message = diagnostics.platform_problem(
        system="Linux", machine="i686", libc=("glibc", "2.35")
    )
    assert message is not None and "Unsupported Linux architecture" in message


def test_platform_problem_other_os_names_supported_platforms() -> None:
    message = diagnostics.platform_problem(system="FreeBSD", machine="amd64")
    assert message is not None
    assert "Windows" in message and "macOS" in message and "Linux" in message


def test_platform_problem_darwin_modern_is_supported() -> None:
    assert diagnostics.platform_problem(
        system="Darwin", machine="arm64", macos_release="14.2", is_rosetta=False
    ) is None


def test_platform_problem_darwin_old_release() -> None:
    message = diagnostics.platform_problem(
        system="Darwin", machine="arm64", macos_release="12.7", is_rosetta=False
    )
    assert message is not None and "too old" in message


def test_platform_problem_darwin_unparseable_release() -> None:
    message = diagnostics.platform_problem(
        system="Darwin", machine="arm64", macos_release="unknown", is_rosetta=False
    )
    assert message is not None and "Could not determine macOS version" in message


def test_platform_problem_darwin_rosetta() -> None:
    message = diagnostics.platform_problem(
        system="Darwin", machine="x86_64", macos_release="14.2", is_rosetta=True
    )
    assert message is not None and "Rosetta" in message


def test_platform_problem_darwin_intel() -> None:
    message = diagnostics.platform_problem(
        system="Darwin", machine="x86_64", macos_release="14.2", is_rosetta=False
    )
    assert message is not None and "Intel Macs" in message


@requires_windows
def test_this_machine_passes_the_gate() -> None:
    assert diagnostics.platform_problem() is None
    assert ui.platform_supported() is True


@requires_windows
def test_doctor_report_reports_windows_hardware() -> None:
    report = diagnostics.report()
    assert report["system"] == "Windows"
    assert report["python_64bit"] is True
    assert report["ram_bytes"] == sysinfo.physical_ram_gb() * 1024 ** 3
    assert report["chip"]
    assert report["inference_backends"][0] == "cpu"
    assert report["platform_problem"] is None


# ── Launcher plumbing ───────────────────────────────────────────────────────

def test_exe_name_per_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("localcode.platform.is_windows", lambda: True)
    assert exe_name("llama-server") == "llama-server.exe"
    monkeypatch.setattr("localcode.platform.is_windows", lambda: False)
    assert exe_name("llama-server") == "llama-server"


def test_ui_binary_name_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("localcode.platform.is_windows", lambda: True)
    assert ui.ui_binary_name() == "localcode-ui.exe"


def test_ui_binary_path_resolves_localcode_ui_exe(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    binary = tmp_path / "localcode-ui.exe"
    binary.write_bytes(b"MZ")
    monkeypatch.setenv("LOCALCODE_UI_BIN", str(binary))
    assert ui.ui_binary_path() == binary


def test_unsupported_platform_message_names_windows() -> None:
    from localcode.entrypoint import _unsupported_platform_message

    message = _unsupported_platform_message()
    assert "Windows" in message
    assert "reports" in message
