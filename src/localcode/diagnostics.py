"""Offline installation/platform diagnostics; never prints credential values."""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
from importlib.metadata import version

SUPPORTED_PLATFORMS = "Windows 10/11 (64-bit), macOS 13+ on Apple silicon, or Linux x86_64/aarch64"


def sysctl(name: str) -> str:
    try:
        return subprocess.check_output(['/usr/sbin/sysctl', '-n', name], stderr=subprocess.DEVNULL,
                                       text=True, timeout=3).strip()
    except (OSError, subprocess.SubprocessError):
        return ''


def _running_under_rosetta() -> bool:
    return sysctl('sysctl.proc_translated') == '1' or sysctl('hw.optional.arm64') == '1'


def _python_is_64bit() -> bool:
    return sys.maxsize > 2 ** 32


def platform_problem(system: str | None = None, machine: str | None = None,
                     macos_release: str | None = None,
                     is_rosetta: bool | None = None,
                     libc: tuple[str, str] | None = None) -> str | None:
    """Why this machine cannot run LocalCode, or ``None`` when it can.

    The arguments exist so the Windows and macOS branches can be tested on one
    machine. Production callers pass nothing and get the live values; the
    Darwin messages and their order are exactly what the macOS-only release
    returned.
    """
    current_system = platform.system() if system is None else system
    current_machine = (platform.machine() if machine is None else machine).lower()

    if current_system == 'Windows':
        # This build ships 64-bit binaries; a 32-bit interpreter cannot spawn
        # them and its ``sys.maxsize`` is the cheapest reliable tell.
        if not _python_is_64bit():
            return ('LocalCode needs 64-bit Windows and a 64-bit Python. This Python is 32-bit: '
                    'install 64-bit Python 3.10+ and reinstall LocalCode.')
        if current_machine not in ('amd64', 'x86_64', 'arm64'):
            return f'Unsupported Windows architecture: {current_machine or "unknown"}.'
        return None

    if current_system == 'Linux':
        # The bundled llama-server and localcode-ui are ELF binaries built for
        # this architecture; a 32-bit interpreter cannot spawn them.
        if not _python_is_64bit():
            return ('LocalCode needs 64-bit Linux and a 64-bit Python. This Python is 32-bit: '
                    'install a 64-bit Python 3.10+ and reinstall LocalCode.')
        if current_machine not in ('x86_64', 'amd64', 'aarch64', 'arm64'):
            return f'Unsupported Linux architecture: {current_machine or "unknown"}.'
        name, release = platform.libc_ver() if libc is None else libc
        # musl and other libcs report no version here and are left alone; only a
        # glibc that is too old for the build baseline is a definite problem.
        if name == 'glibc' and release:
            parts = release.split('.')
            try:
                too_old = (int(parts[0]), int(parts[1])) < (2, 28)
            except (IndexError, ValueError):
                too_old = False
            if too_old:
                return (f'glibc {release} is too old for the bundled binaries. Upgrade to '
                        'glibc 2.28 or newer (Ubuntu 20.04, Debian 10, Fedora 29 or later).')
        return None

    if current_system != 'Darwin':
        return (f'This build requires {SUPPORTED_PLATFORMS}; '
                f'this machine reports {current_system or "unknown"}.')

    if current_machine != 'arm64':
        rosetta = _running_under_rosetta() if is_rosetta is None else is_rosetta
        if rosetta:
            return ('Python is running under Rosetta. Open a native Apple silicon terminal, '
                    'install an arm64 Python or uv, then reinstall LocalCode there.')
        return 'Intel Macs are not supported by the bundled Apple silicon binaries.'
    release = platform.mac_ver()[0] if macos_release is None else macos_release
    if not release or not release.split('.')[0].isdigit():
        return 'Could not determine macOS version. LocalCode requires macOS 13 or newer.'
    if int(release.split('.')[0]) < 13:
        return f'macOS {release} is too old. Upgrade to macOS 13 or newer.'
    return None


def report() -> dict:
    from localcode import __version__
    from localcode.platform import sysinfo
    try:
        installed = version('localcode')
    except Exception:
        installed = __version__
    system_name = platform.system()
    if system_name == 'Darwin':
        chip = sysctl('machdep.cpu.brand_string')
        ram_bytes = sysctl('hw.memsize')
    elif system_name in ('Windows', 'Linux'):
        chip = sysinfo.cpu_info().model
        ram_bytes = sysinfo.physical_ram_gb() * 1024 ** 3
    else:
        chip = ''
        ram_bytes = ''
    return {
        'version': installed, 'python': sys.version.split()[0],
        'python_executable': sys.executable, 'localcode_on_path': shutil.which('localcode'),
        'system': system_name, 'architecture': platform.machine(),
        'macos': platform.mac_ver()[0], 'chip': chip, 'ram_bytes': ram_bytes,
        'python_64bit': sysinfo.python_is_64bit(),
        'cpu_cores': sysinfo.cpu_info().count,
        'gpus': [{'name': gpu.name, 'vendor': gpu.vendor, 'integrated': gpu.integrated}
                 for gpu in sysinfo.gpus()],
        'inference_backends': list(sysinfo.inference_backends()),
        'platform_problem': platform_problem(),
        'network_configuration_present': {name: bool(os.environ.get(name)) for name in (
            'HTTPS_PROXY', 'HTTP_PROXY', 'https_proxy', 'http_proxy', 'SSL_CERT_FILE',
            'REQUESTS_CA_BUNDLE', 'PIP_INDEX_URL', 'UV_INDEX_URL', 'UV_DEFAULT_INDEX')},
        'local_services': service_report(),
    }


def service_report() -> dict:
    """Read-only local diagnosis: no API keys, prompts or full process arguments."""
    from .model_files import model_files
    from .models_catalog import model_dir
    from .ui.ports import find_running
    result = {'context': os.environ.get('LOCALCODE_CONTEXT', 'minimal'),
              'models_dir': str(model_dir()), 'installed_models': len(model_files(model_dir()))}
    try:
        processes = subprocess.check_output(['ps', '-axo', 'pid,ppid,rss,comm'], text=True, timeout=3,
                                            stderr=subprocess.DEVNULL)
        servers = []
        for line in processes.splitlines():
            fields = line.strip().split(None, 3)
            if len(fields) == 4 and os.path.basename(fields[3]) == 'llama-server':
                servers.append({'pid': int(fields[0]), 'parent_pid': int(fields[1]), 'rss_kb': int(fields[2])})
        result['model_processes'] = servers
    except (OSError, ValueError, subprocess.SubprocessError):
        # Windows has no ``ps``; process enumeration arrives with the Job Object
        # work in M4. A missing report is honest, a wrong one is not.
        result['model_processes'] = None
    try:
        running = find_running()
        result['supervisor_found'] = running is not None
        if running:
            result['control_port'] = running[0]
            result['server'] = {key: running[1][key] for key in (
                'version', 'state', 'current', 'port', 'inference_port', 'server_running',
                'server_ready', 'process_id', 'exit_code', 'ctx', 'warmup',
            ) if key in running[1]}
    except (OSError, ValueError):
        result['supervisor_found'] = False
    return result


def main() -> int:
    print(json.dumps(report(), indent=2))
    return 0
