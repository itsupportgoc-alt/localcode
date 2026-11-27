"""Build script. Cython compilation is OPT-IN, not the default.

Cython used to run by default on `pip install -e .`, producing 92 MB of
.c files plus ~35 .so files that shadowed .py edits. That caused two
real problems: (1) every local .py fix stayed invisible until the user
knew to purge .so files manually, and (2) VSCode's Python indexer
burned a full CPU core indexing the generated .c files.

Now: no Cython unless the builder explicitly opts in via env var
`LOCALCODE_WITH_CYTHON=1`. Wheels for distribution can set that.
Editable dev installs run the source directly — faster to install,
edits take effect immediately, no hidden shadowing.
"""
import os
import platform
import sys
from pathlib import Path
from setuptools import setup

ext_modules = []

if os.environ.get("LOCALCODE_WITH_CYTHON"):
    try:
        from Cython.Build import cythonize
        source_dir = Path("src/localcode")
        py_files = []
        for f in sorted(source_dir.rglob("*.py")):
            name = f.name
            if name in ("__init__.py", "__main__.py"):
                continue
            py_files.append(str(f))
        if py_files:
            ext_modules = cythonize(
                py_files,
                compiler_directives={"language_level": "3"},
                quiet=True,
            )
    except ImportError:
        pass


from setuptools.command.build_py import build_py

#: Shipped binaries. The extension-less names are the macOS/Linux builds; the
#: ``.exe`` names are the Windows builds (see WINDOWS_PORT_PROGRESS.md).
BUNDLED_BINARIES = (
    "llama-server",
    "localcode-ui",
    "llama-server.exe",
    "localcode-ui.exe",
)


class CustomBuildPy(build_py):
    """Include binary and data files that setuptools normally skips."""
    def build_package_data(self):
        super().build_package_data()
        # Copy the shipped binaries (llama-server, the UI runtime)
        import shutil
        dst_dir = Path(self.build_lib) / "localcode" / "bin"
        for name in BUNDLED_BINARIES:
            src = Path("src/localcode/bin") / name
            if src.exists():
                dst_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(src), str(dst_dir / name))

# Every release wheel ships platform binaries, so none of them may claim to be
# pure Python for any platform. macOS pins its Mach-O arm64 tag (macOS 13+);
# Windows pins win_amd64 for the PE32+ x86-64 executables built for the port.
_options: dict = {}
if sys.platform == "darwin":
    _options["bdist_wheel"] = {"plat_name": "macosx_13_0_arm64"}
elif sys.platform == "win32":
    _options["bdist_wheel"] = {"plat_name": "win_amd64"}
elif sys.platform.startswith("linux"):
    # The wheel carries ELF binaries built on this machine, so it must never be
    # tagged as universal. ``linux_<arch>`` is what pip resolves for a local
    # wheel; the GitHub release workflow attaches it as a downloadable asset.
    _machine = platform.machine().lower()
    _arch = "aarch64" if _machine in ("aarch64", "arm64") else "x86_64"
    _options["bdist_wheel"] = {"plat_name": f"linux_{_arch}"}

setup(
    ext_modules=ext_modules,
    cmdclass={"build_py": CustomBuildPy},
    options=_options,
    package_data={
        "localcode": ["bin/llama-server", "bin/localcode-ui",
                      "bin/llama-server.exe", "bin/localcode-ui.exe",
                      "bin/*.dylib",
                      "ui/plugin/*.ts", "ui/FORK_COMMIT"],
    },
    exclude_package_data={
        "localcode": ["*.c"],
    },
)
