#!/usr/bin/env bash
# Build the vendored llama.cpp fork for Linux (x86_64 or aarch64).
#
# Produces llama-server, llama-bench and llama-cli from llama-cpp-turboquant/
# and copies them into one stable folder (build/linux/llama-<backend>/bin).
#
# Only llama-server is needed at runtime; the other two are useful for checking
# a machine's speed and backend support.
#
#   scripts/linux/build_llama_server.sh                 # cpu profile
#   BACKEND=cuda scripts/linux/build_llama_server.sh    # NVIDIA (needs CUDA toolkit)
#   BACKEND=vulkan scripts/linux/build_llama_server.sh  # Vulkan (needs Vulkan headers)
#
# Environment: BACKEND (cpu|cuda|vulkan), JOBS, BUILD_DIR, CC, CXX.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SRC="$ROOT/llama-cpp-turboquant"
BACKEND="${BACKEND:-cpu}"
BUILD_DIR="${BUILD_DIR:-$ROOT/build/linux/llama-$BACKEND}"
JOBS="${JOBS:-$(nproc 2>/dev/null || echo 4)}"

if [ ! -f "$SRC/CMakeLists.txt" ]; then
  echo "llama.cpp source not found: $SRC" >&2
  exit 1
fi

missing=()
command -v cmake >/dev/null 2>&1 || missing+=("cmake")
if [ -z "${CC:-}" ]; then command -v cc >/dev/null 2>&1 || missing+=("gcc"); else command -v "$CC" >/dev/null 2>&1 || missing+=("$CC"); fi
if [ -z "${CXX:-}" ]; then command -v c++ >/dev/null 2>&1 || missing+=("g++"); else command -v "$CXX" >/dev/null 2>&1 || missing+=("$CXX"); fi
if [ ${#missing[@]} -gt 0 ]; then
  echo "missing build tools: ${missing[*]}" >&2
  echo "install them first, for example:" >&2
  echo "  Debian/Ubuntu:  sudo apt-get install -y build-essential cmake" >&2
  echo "  Fedora:         sudo dnf install -y gcc gcc-c++ make cmake" >&2
  echo "  Arch:           sudo pacman -S --needed base-devel cmake" >&2
  exit 1
fi

case "$BACKEND" in
  cpu)    GPU_FLAG="-DGGML_CUDA=OFF -DGGML_VULKAN=OFF" ;;
  cuda)   GPU_FLAG="-DGGML_CUDA=ON -DGGML_VULKAN=OFF" ;;
  vulkan) GPU_FLAG="-DGGML_CUDA=OFF -DGGML_VULKAN=ON" ;;
  *) echo "unknown BACKEND: $BACKEND (cpu, cuda or vulkan)" >&2; exit 1 ;;
esac

echo "cmake:    $(cmake --version | head -1)"
echo "source:   $SRC"
echo "build:    $BUILD_DIR"
echo "backend:  $BACKEND"

# shellcheck disable=SC2086
cmake -S "$SRC" -B "$BUILD_DIR" \
  -DCMAKE_BUILD_TYPE=Release \
  -DLLAMA_BUILD_TESTS=OFF \
  -DLLAMA_BUILD_EXAMPLES=OFF \
  -DLLAMA_CURL=OFF \
  -DGGML_NATIVE=ON \
  $GPU_FLAG

cmake --build "$BUILD_DIR" --config Release --target llama-server llama-bench llama-cli --parallel "$JOBS"

OUT="$BUILD_DIR/bin"
mkdir -p "$OUT"
for name in llama-server llama-bench llama-cli; do
  # llama.cpp already writes executables into $BUILD_DIR/bin, which is $OUT.
  # Only go looking elsewhere when the binary is not there.
  if [ ! -x "$OUT/$name" ]; then
    found="$(find "$BUILD_DIR" -type f -name "$name" -print -quit)"
    if [ -z "$found" ]; then
      echo "build finished but $name is missing" >&2
      exit 1
    fi
    cp -f "$found" "$OUT/$name"
  fi
  chmod +x "$OUT/$name"
done

echo
echo "artefacts in $OUT"
ls -l "$OUT"
"$OUT/llama-server" --version || true
