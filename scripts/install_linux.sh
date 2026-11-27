#!/usr/bin/env bash
# Install LocalCode on Linux from a source checkout.
#
#   git clone <repo> && cd localcode
#   scripts/install_linux.sh                 # build everything, install for this user
#   scripts/install_linux.sh --artifacts-only  # build wheel + binaries, install nothing
#   scripts/install_linux.sh --venv ~/localcode-venv
#
# What it does, in order:
#   1. checks the toolchain (python3 >= 3.10, cmake, a C compiler, git)
#   2. builds llama-server from llama-cpp-turboquant/        (scripts/linux/build_llama_server.sh)
#   3. copies it into src/localcode/bin/ so the wheel ships it
#   4. builds the localcode-ui binary from the pinned fork commit (needs bun)
#   5. builds the wheel (tagged linux_<arch>, it contains ELF binaries)
#   6. installs it: --user by default, or into --venv
#
# Nothing here needs root. Package installation for the toolchain does, and the
# script prints the exact command instead of running it.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WHEEL_DIR="$ROOT/build/linux/dist"
VENV=""
ARTIFACTS_ONLY=0
SKIP_LLAMA=0
SKIP_UI=0
BACKEND="${BACKEND:-cpu}"

usage() {
  sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'
  exit "${1:-0}"
}

while [ $# -gt 0 ]; do
  case "$1" in
    --artifacts-only) ARTIFACTS_ONLY=1 ;;
    --venv) VENV="${2:-}"; shift ;;
    --skip-llama) SKIP_LLAMA=1 ;;
    --skip-ui) SKIP_UI=1 ;;
    --wheel-dir) WHEEL_DIR="${2:-}"; shift ;;
    -h|--help) usage 0 ;;
    *) echo "unknown option: $1" >&2; usage 1 ;;
  esac
  shift
done

say() { printf '\n==> %s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

# ── 1. toolchain ────────────────────────────────────────────────────────────
say "checking the toolchain"

PYTHON="${PYTHON:-python3}"
command -v "$PYTHON" >/dev/null 2>&1 || die "python3 not found"
"$PYTHON" - <<'PY' || exit 1
import sys
if sys.version_info < (3, 10):
    sys.exit(f"python 3.10+ is required, found {sys.version.split()[0]}")
if sys.maxsize <= 2 ** 32:
    sys.exit("a 64-bit Python is required")
print("python", sys.version.split()[0])
PY

pkg_hint() {
  if [ -f /etc/os-release ]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    case "${ID:-}${ID_LIKE:-}" in
      *debian*|*ubuntu*) echo "  sudo apt-get update && sudo apt-get install -y build-essential cmake git curl" ;;
      *fedora*|*rhel*|*centos*) echo "  sudo dnf install -y gcc gcc-c++ make cmake git curl" ;;
      *arch*) echo "  sudo pacman -S --needed base-devel cmake git curl" ;;
      *suse*) echo "  sudo zypper install -y gcc gcc-c++ make cmake git curl" ;;
      *) echo "  install build-essential/cmake/git/curl with your package manager" ;;
    esac
  else
    echo "  install cmake, a C/C++ compiler, git and curl with your package manager"
  fi
}

missing=()
for tool in cmake git curl; do
  command -v "$tool" >/dev/null 2>&1 || missing+=("$tool")
done
command -v cc >/dev/null 2>&1 || missing+=("gcc")
command -v c++ >/dev/null 2>&1 || missing+=("g++")
if [ "$SKIP_UI" -eq 0 ] && ! command -v bun >/dev/null 2>&1; then
  missing+=("bun")
fi
if [ ${#missing[@]} -gt 0 ]; then
  printf 'missing: %s\n' "${missing[*]}"
  pkg_hint
  if printf '%s\n' "${missing[@]}" | grep -qx bun; then
    echo "  bun (needed to build the UI): curl -fsSL https://bun.sh/install | bash"
    echo "  or re-run with --skip-ui if src/localcode/bin/localcode-ui already exists"
  fi
  exit 1
fi

# ── 2. llama-server ─────────────────────────────────────────────────────────
LLAMA_BIN="$ROOT/build/linux/llama-$BACKEND/bin/llama-server"
if [ "$SKIP_LLAMA" -eq 1 ]; then
  say "skipping the llama.cpp build (--skip-llama)"
else
  say "building llama-server ($BACKEND)"
  BACKEND="$BACKEND" "$ROOT/scripts/linux/build_llama_server.sh"
fi
[ -x "$LLAMA_BIN" ] || die "llama-server was not produced at $LLAMA_BIN"

say "bundling llama-server into the package"
cp -f "$LLAMA_BIN" "$ROOT/src/localcode/bin/llama-server"
chmod +x "$ROOT/src/localcode/bin/llama-server"

# ── 3. UI binary ────────────────────────────────────────────────────────────
UI_BIN="$ROOT/src/localcode/bin/localcode-ui"
if [ "$SKIP_UI" -eq 1 ]; then
  say "skipping the UI build (--skip-ui)"
  [ -x "$UI_BIN" ] || die "no localcode-ui binary at $UI_BIN; drop one in or build without --skip-ui"
else
  say "building localcode-ui from the pinned fork commit"
  "$ROOT/scripts/build_ui_binary.sh"
  chmod +x "$UI_BIN"
fi

# ── 4. wheel ────────────────────────────────────────────────────────────────
say "building the wheel"
mkdir -p "$WHEEL_DIR"
"$PYTHON" -m pip wheel --no-deps -w "$WHEEL_DIR" "$ROOT"
WHEEL="$(ls -t "$WHEEL_DIR"/localcode-*.whl 2>/dev/null | head -1 || true)"
if [ -z "$WHEEL" ]; then
  echo "error: the build produced no localcode wheel. Files in $WHEEL_DIR:" >&2
  ls -1 "$WHEEL_DIR" >&2 || true
  echo "An 'UNKNOWN-0.0.0' wheel means the build backend could not read" >&2
  echo "[project] in pyproject.toml; upgrade setuptools (>=77) and retry." >&2
  exit 1
fi
echo "wheel: $WHEEL"

if [ "$ARTIFACTS_ONLY" -eq 1 ]; then
  say "artefacts only: nothing was installed"
  echo "wheel:        $WHEEL"
  echo "llama-server: $ROOT/src/localcode/bin/llama-server"
  echo "localcode-ui: $UI_BIN"
  exit 0
fi

# ── 5. install ──────────────────────────────────────────────────────────────
if [ -n "$VENV" ]; then
  say "installing into the venv $VENV"
  "$PYTHON" -m venv "$VENV"
  "$VENV/bin/python" -m pip install --upgrade pip >/dev/null
  "$VENV/bin/python" -m pip install --force-reinstall "$WHEEL"
  LC="$VENV/bin/localcode"
else
  say "installing for this user"
  if ! "$PYTHON" -m pip install --user --force-reinstall "$WHEEL"; then
    cat >&2 <<'MSG'

pip refused to install into the system Python (PEP 668 "externally managed
environment"). Pick one of these and re-run:

  scripts/install_linux.sh --venv ~/.local/share/localcode/venv   # self-contained
  python3 -m venv .venv && scripts/install_linux.sh --venv .venv  # in this checkout

MSG
    exit 1
  fi
  SCRIPTS_DIR="$("$PYTHON" -c 'import sysconfig; print(sysconfig.get_path("scripts", "posix_user"))')"
  LC="$SCRIPTS_DIR/localcode"
fi

if [ ! -x "$LC" ]; then
  die "the install finished but no localcode executable was found at $LC"
fi

mkdir -p "$HOME/.local/bin"
if [ "$(readlink -f "$HOME/.local/bin/localcode" 2>/dev/null || true)" != "$(readlink -f "$LC")" ]; then
  ln -sf "$LC" "$HOME/.local/bin/localcode"
fi

say "installed"
echo "executable: $LC"
echo "on PATH as: $HOME/.local/bin/localcode (add ~/.local/bin to PATH if it is missing)"
echo
echo "Next:"
echo "  localcode --version        # 0.5.43rc14 or newer"
echo "  localcode doctor           # should report platform_problem: null"
echo "  localcode ~/your-project   # first run downloads/loads a model"
