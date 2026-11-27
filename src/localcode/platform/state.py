"""Where LocalCode keeps its state, per platform.

The macOS layout is the one the original project chose and is reproduced here
**byte for byte** as the default on every non-Windows platform:

    ~/.localcode/                          config.toml, global state
    ~/.local/share/localcode/models/       GGUF weights
    ~/.local/share/localcode-agent/run/    supervisor log, auth, session config

Windows has no XDG convention and never had those directories, so state moves
to the platform's own per-user locations, which is what Windows users (and
their backup/roaming profiles) expect:

    %LOCALAPPDATA%\\LocalCode\\               config.toml, state, logs
    %LOCALAPPDATA%\\LocalCode\\models\\        GGUF weights
    %LOCALAPPDATA%\\LocalCode\\run\\           supervisor log, auth, session config

Why ``LOCALAPPDATA`` and not ``APPDATA``: ``APPDATA`` is the *roaming* profile
and everything here (10 GB GGUFs, logs, tokens, PID files) must not sync to a
domain server. ``APPDATA`` stays reserved for a small human-edited config in a
later milestone; today both resolve to ``%LOCALAPPDATA%`` so nobody has to
reason about two roots.

Every function takes optional ``plat``/``env`` arguments. Production callers
pass nothing (the current interpreter and ``os.environ``); tests use them to
exercise both platform branches on one machine.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Mapping

APP_DIR_NAME = "LocalCode"

#: Environment overrides that win on every platform (kept for compatibility
#: with the existing launcher and the test suite).
STATE_OVERRIDE_ENV = "LOCALCODE_STATE_DIR"
CONFIG_OVERRIDE_ENV = "LOCALCODE_CONFIG_DIR"
MODELS_OVERRIDE_ENV = "LOCALCODE_MODEL_DIR"
RUN_OVERRIDE_ENV = "LOCALCODE_AGENT_RUN_DIR"


def current_platform() -> str:
    """``sys.platform``: ``win32``, ``darwin`` or ``linux``."""
    return sys.platform


def _env(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if env is None else env


def _plat(plat: str | None) -> str:
    return current_platform() if plat is None else plat


def _windows_root(env: Mapping[str, str], variable: str, fallback: tuple[str, ...]) -> Path:
    """Resolve a Windows per-user root, falling back to the canonical profile path.

    ``LOCALAPPDATA`` is normally set; a service account or a stripped
    environment may not set it, and ``Path.home() / "AppData" / ...`` is the
    documented location in that case. The path must still be per-user, so we
    never fall back to ``C:\\ProgramData``.
    """
    value = env.get(variable)
    if value:
        return Path(value)
    return Path.home().joinpath(*fallback)


def state_dir(plat: str | None = None, env: Mapping[str, str] | None = None) -> Path:
    """Root for LocalCode's own state (config, logs, sessions, models)."""
    environ = _env(env)
    override = environ.get(STATE_OVERRIDE_ENV) or environ.get("LOCALCODE_HOME")
    if override:
        return Path(override).expanduser()
    if _plat(plat) == "win32":
        return _windows_root(environ, "LOCALAPPDATA", ("AppData", "Local")) / APP_DIR_NAME
    return Path.home() / ".localcode"


def config_dir(plat: str | None = None, env: Mapping[str, str] | None = None) -> Path:
    """Directory holding ``config.toml``.

    Non-Windows keeps ``~/.localcode`` (identical to :func:`state_dir`, which is
    what the original code assumed). Windows keeps it beside the rest of the
    state so one folder is the whole install's private data.
    """
    environ = _env(env)
    override = environ.get(CONFIG_OVERRIDE_ENV) or environ.get("LOCALCODE_HOME")
    if override:
        return Path(override).expanduser()
    if _plat(plat) == "win32":
        return _windows_root(environ, "LOCALAPPDATA", ("AppData", "Local")) / APP_DIR_NAME
    return Path.home() / ".localcode"


def models_dir(plat: str | None = None, env: Mapping[str, str] | None = None) -> Path:
    """Default directory for downloaded GGUF weights."""
    environ = _env(env)
    override = environ.get(MODELS_OVERRIDE_ENV) or environ.get("LOCALCODE_MODELS_DIR")
    if override:
        return Path(override).expanduser()
    if _plat(plat) == "win32":
        return state_dir(plat, environ) / "models"
    return Path.home() / ".local" / "share" / "localcode" / "models"


def run_dir(plat: str | None = None, env: Mapping[str, str] | None = None) -> Path:
    """Scratch directory for the supervisor and launcher (logs, auth, config)."""
    environ = _env(env)
    override = environ.get(RUN_OVERRIDE_ENV)
    if override:
        return Path(override).expanduser()
    if _plat(plat) == "win32":
        return state_dir(plat, environ) / "run"
    return Path.home() / ".local" / "share" / "localcode-agent" / "run"


def bin_dir(plat: str | None = None, env: Mapping[str, str] | None = None) -> Path:
    """Where a manually dropped ``llama-server`` binary is looked up.

    macOS/Linux keep ``~/.local/share/localcode`` (the original drop-in spot);
    Windows uses the state root so one folder holds the executable and the
    models it serves.
    """
    if _plat(plat) == "win32":
        return state_dir(plat, env)
    return Path.home() / ".local" / "share" / "localcode"


def lookup_cache_path(plat: str | None = None, env: Mapping[str, str] | None = None) -> Path:
    """File passed to ``llama-server --lookup-cache-dynamic``.

    The original launcher used a fixed ``/tmp`` path. macOS keeps that exact
    path; Windows has no ``/tmp``, so the cache lives in the run directory
    beside the supervisor log and auth file.
    """
    if _plat(plat) == "win32":
        return run_dir(plat, env) / "localcode-lookup.bin"
    return Path("/tmp") / "localcode-lookup.bin"


def lock_dir(plat: str | None = None, env: Mapping[str, str] | None = None) -> Path:
    """Directory for machine-wide singleton locks (``supervisor.lock``)."""
    environ = _env(env)
    if _plat(plat) == "win32":
        return state_dir(plat, environ)
    # The original layout puts the lock beside (not inside) the run directory.
    return run_dir(plat, environ).parent
