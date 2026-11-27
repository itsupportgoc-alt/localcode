#!/usr/bin/env bash
# Rebuild the bundled UI binary (src/localcode/bin/localcode-ui) from the exact
# fork commit in src/localcode/ui/FORK_COMMIT, in a neutral directory so no
# developer path is embedded. Prints the sha256; CI compares it.
#
#   scripts/build_ui_binary.sh            # build + install into src/localcode/bin
#   scripts/build_ui_binary.sh --check    # build only, compare sha256 with the bundled one
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
COMMIT="$(tr -d '[:space:]' < "$ROOT/src/localcode/ui/FORK_COMMIT")"
REPO="${LOCALCODE_UI_FORK_REPO:-https://github.com/mjwsolo/opencode.git}"
WORK="${LOCALCODE_UI_BUILD_DIR:-/tmp/localcode-ui-build}"
command -v bun >/dev/null || { echo "bun is required (https://bun.sh)"; exit 1; }
# The v2 runtime's build scripts require the bun release named in its package.json (1.4.2 or later).
case "$(bun --version)" in 0.*|1.[0-3].*|1.4.[01]) echo "bun 1.4.2 or later is required (found $(bun --version))"; exit 1;; esac
mkdir -p "$WORK"
if [ ! -d "$WORK/opencode/.git" ]; then git clone -q "$REPO" "$WORK/opencode"; fi
git -C "$WORK/opencode" fetch -q origin
# Undo complete patch stacks first, including later edits to patch-created files.
PATCHES=("$ROOT"/patches/ui/*.patch)
for ((i=${#PATCHES[@]}-1; i>=0; i--)); do
  patch="${PATCHES[$i]}"
  [ -f "$patch" ] || continue
  if git -C "$WORK/opencode" apply --reverse --check "$patch" 2>/dev/null; then
    git -C "$WORK/opencode" apply --reverse "$patch"
  fi
done
# Reset cannot remove untracked files introduced by product patches. Remove only
# exact patch-created copies; never discard a modified file or follow a symlink.
python3 - "$ROOT/patches/ui" "$WORK/opencode" <<'PY'
import pathlib, re, subprocess, sys
patches, repo = map(pathlib.Path, sys.argv[1:])
for patch in patches.glob("*.patch"):
    for section in patch.read_text().split("diff --git ")[1:]:
        if "new file mode 100644\n" not in section or "--- /dev/null\n" not in section:
            continue
        match = re.search(r"^\+\+\+ b/(.+)$", section, re.M)
        if not match:
            raise RuntimeError(f"Unrecognized new-file patch: {patch.name}")
        relative = pathlib.Path(match[1])
        if relative.is_absolute() or ".." in relative.parts:
            raise RuntimeError("Unsafe patch path")
        tracked = subprocess.run(["git", "cat-file", "-e", f"HEAD:{relative}"],
                                 cwd=repo, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        target = repo / relative
        if tracked.returncode == 0:
            continue
        if target.is_symlink() or not target.resolve().is_relative_to(repo.resolve()):
            raise RuntimeError(f"Refusing a symlink at patch-created path: {relative}")
        if not target.exists():
            continue
        body = section[section.index("\n@@") + 1:]
        expected = "".join(line[1:] for line in body.splitlines(keepends=True) if line.startswith("+")).encode()
        if target.read_bytes() != expected:
            raise RuntimeError(f"Patch-created file was modified; preserve it before rebuilding: {relative}")
        target.unlink()
PY
# A previous build leaves the product patches applied; start from a clean tree
# or the checkout of a different commit refuses.
git -C "$WORK/opencode" reset -q --hard
# Files a retired patch set created stay behind as untracked files and would block checking out a
# commit that tracks them (the v2 fork carries 0001-0008 itself). This clone is build-only.
git -C "$WORK/opencode" clean -fdq
git -C "$WORK/opencode" checkout -q "$COMMIT"
# Product UI changes kept alongside the pinned source until upstreamed. Patches 0001-0008 are
# folded into the v2 fork itself, so this set is empty until a new product change needs one.
for patch in "$ROOT"/patches/ui/*.patch; do
  [ -f "$patch" ] || continue
  if ! git -C "$WORK/opencode" apply --reverse --check "$patch" 2>/dev/null; then
    git -C "$WORK/opencode" apply "$patch"
  fi
done
( cd "$WORK/opencode" && bun install --frozen-lockfile --ignore-scripts >/dev/null )
# Validate the native render-buffer contracts before bundling the UI.
( cd "$WORK/opencode/packages/tui" && bun test test/ui/solid-quote.test.ts test/ui/message-panel.test.ts test/ui/first-response-note.test.ts )
# The runtime shows this in its footer. A release candidate is promoted to the final version
# without a rebuild, so bake the release's base version (0.5.42 for 0.5.42rc3).
PYVER="$(sed -n 's/^version = "\(.*\)"/\1/p' "$ROOT/pyproject.toml" | head -1)"
export OPENCODE_VERSION="$(echo "$PYVER" | sed -E 's/(a|b|rc)[0-9]+$//')"
# opencode v2: the CLI (and the UI it embeds) builds from packages/cli; the browser app is not bundled.
( cd "$WORK/opencode/packages/cli" && bun run script/build.ts --single --skip-install --skip-web-ui >/dev/null )
OUT="$(ls "$WORK"/opencode/packages/cli/dist/*/bin/localcode | head -1)"
# Per platform: Mach-O arm64 on macOS, ELF for this machine's architecture on Linux.
if [ "$(uname -s)" = "Darwin" ]; then
  EXPECT_ARCH='arm64'
else
  case "$(uname -m)" in
    x86_64|amd64) EXPECT_ARCH='x86-64' ;;
    aarch64|arm64) EXPECT_ARCH='ARM aarch64' ;;
    *) EXPECT_ARCH="$(uname -m)" ;;
  esac
fi
file "$OUT" | grep -q "$EXPECT_ARCH" || { echo "unexpected architecture: $(file "$OUT")"; exit 1; }
# On macOS the binary is committed to this repository, whose host rejects files of
# 100 MiB or more. Release builds do not commit it (it becomes a release asset,
# limit 2 GiB), so they raise the ceiling with LOCALCODE_UI_MAX_BYTES.
# wc -c is used because stat's -f/-c flags differ between BSD and GNU.
SIZE="$(wc -c < "$OUT" | tr -d '[:space:]')"
MAX_BYTES="${LOCALCODE_UI_MAX_BYTES:-104857600}"
[ "$SIZE" -lt "$MAX_BYTES" ] || {
  echo "UI binary is $SIZE bytes; the limit is $MAX_BYTES bytes";
  echo "(set LOCALCODE_UI_MAX_BYTES higher for a build that is not committed)";
  exit 1;
}
python3 "$ROOT/scripts/check_ui_paths.py" "$OUT"
# shasum is a Perl script that some minimal Linux images omit; sha256sum is coreutils.
sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
  else shasum -a 256 "$1" | cut -d' ' -f1; fi
}
SHA="$(sha256_of "$OUT")"
echo "built $OUT"; echo "sha256 $SHA (fork $COMMIT)"
if [ "${1:-}" = "--check" ]; then
  HAVE="$(sha256_of "$ROOT/src/localcode/bin/localcode-ui")"
  [ "$SHA" = "$HAVE" ] && echo "bundled binary matches" || { echo "bundled binary sha256 $HAVE differs"; exit 1; }
  exit 0
fi
# Install as a new file: overwriting a binary that has already run in place
# leaves macOS with a stale code-signature cache, and the new one is killed.
cp "$OUT" "$ROOT/src/localcode/bin/localcode-ui.new"; chmod 755 "$ROOT/src/localcode/bin/localcode-ui.new"
mv -f "$ROOT/src/localcode/bin/localcode-ui.new" "$ROOT/src/localcode/bin/localcode-ui"
echo "installed into src/localcode/bin/localcode-ui"
