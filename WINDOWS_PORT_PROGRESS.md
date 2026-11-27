# LocalCode Windows Port — Progress

Fork of `mjwsolo/localcode` @ `1ca053d` (v0.5.43rc14, Apache-2.0).
Audit: [`WINDOWS_PORT_AUDIT.md`](WINDOWS_PORT_AUDIT.md). Phase 1 is complete and reviewed.

| Milestone | Scope | Status |
|---|---|---|
| M0 | Fork skeleton, platform seam, tests, docs | **Done** |
| M1 | Windows RAM/CPU/GPU detection, `%LOCALAPPDATA%` state, launch gate | **Done** |
| M2 | Build `llama-server.exe` (CPU) and serve a real GGUF | **Done** (MSVC path unverified) |
| M3 | Build `localcode-ui.exe`, run the TUI + tools | **Done** (installed and driven end-to-end on this PC) |
| M4 | Job Objects, teardown, cancel, console control events | Pending |
| M5 | Windows model fit/`recommend` recalibration | Pending |
| M6 | Windows permission/safety layer | Pending |
| M7 | Installer, packaging, model guide, limitations | Pending |

---

## M0 — Fork skeleton

* The upstream tree now lives at the workspace root; `_upstream/` remains a
  read-only reference clone and was **not** modified.
* `src/localcode/platform/` added as the single OS seam:
  * `state.py` — state/config/models/run/bin/lock directories.
  * `sysinfo.py` — RAM, CPU, GPU, Vulkan and backend detection.
  * `__init__.py` — `is_windows()`, `exe_name()`.
* `src/localcode/bin/` contains only a README: no Mach-O binary and no Metal
  bundle is carried into the Windows tree (policy in `src/localcode/bin/README.md`).
* `LICENSE`, `NOTICE`, `PATCHES.md` and the vendored llama.cpp tree are untouched,
  so the Apache-2.0 notices and the fork's patch contract still hold.
* Tests live in `tests/test_windows_platform.py` and run on this PC.

## M1 — Detection, state paths, launch gate

### What changed (all edits are additive platform dispatch; macOS defaults are identical)

| File | Change |
|---|---|
| `src/localcode/platform/state.py` | New. Windows → `%LOCALAPPDATA%\LocalCode\{,models,run}`; macOS/Linux → `~/.localcode`, `~/.local/share/localcode/models`, `~/.local/share/localcode-agent/run`. `LOCALCODE_STATE_DIR`, `LOCALCODE_CONFIG_DIR`, `LOCALCODE_MODEL_DIR`, `LOCALCODE_AGENT_RUN_DIR` override on every platform. |
| `src/localcode/platform/sysinfo.py` | New. `GlobalMemoryStatusEx` on Windows, `sysctl hw.memsize` on macOS (same call as before), `/proc/meminfo` on Linux. CPU name from the registry (no WMI child process), GPU names from `EnumDisplayDevicesW`, `vulkan-1.dll` probe, `inference_backends()` with CPU mandatory. |
| `src/localcode/paths.py` | `GLOBAL_STATE_DIR` now comes from the platform layer. Module attribute is still monkeypatchable, so existing tests keep working. |
| `src/localcode/config.py` | `get_home_dir()` / `get_config_path()` dispatch to the platform layer; `LOCALCODE_HOME` still wins. |
| `src/localcode/models_catalog.py` | `DEFAULT_MODEL_DIR` and `_system_ram_gb()` use the platform layer. The silent "16 GB on Windows" fallback is gone. |
| `src/localcode/runtime.py` | `_system_ram_gb()` delegates to the shared probe (memoisation kept). |
| `src/localcode/events.py` | `session_info` records RAM/CPU/GPU/backends on Windows; the Darwin block is untouched. |
| `src/localcode/recommendations.py` | Hardware identity on Windows uses the same two keys the macOS probe records, and still returns `{}` when the machine is unidentifiable. |
| `src/localcode/ui/__init__.py` | `run_dir()` via the platform layer; new `ui_binary_name()` resolves `localcode-ui.exe`; docstring notes the Windows run dir. |
| `src/localcode/ui/supervisor.py` | Models-dir default and `supervisor.lock` location via the platform layer (identical paths on macOS). |
| `src/localcode/model_files.py` | Searches the platform models dir; extra Windows candidate roots can be added in M5. |
| `src/localcode/bootstrap.py` | Binary lookup uses `llama-server.exe` on Windows and the platform bin dir. |
| `src/localcode/diagnostics.py` | `platform_problem()` accepts injectable inputs (testable), accepts 64-bit Windows, keeps every Darwin message and its order, and reports a specific 32-bit-Python refusal. `report()` adds `python_64bit`, `cpu_cores`, `gpus`, `inference_backends`. `ps` stderr is suppressed on machines whose `ps` lacks `-axo`. |
| `src/localcode/entrypoint.py` | Unsupported-platform message names both supported platforms; missing-binary message no longer claims a macOS-only install. |
| `tests/test_config.py`, `tests/test_ui_launch.py` | Three assertions encoded the macOS default path / old wording. They now assert the platform-appropriate default (macOS branch still asserted explicitly) and skip the Mach-O-presence check on Windows with a pointer to M3. |

### Launch gate behaviour on this PC

```
$ python -m localcode
localcode: the app binary (localcode-ui) is missing from this install. Reinstall with `pip install -U localcode`.
(exit 1)
```

The gate no longer rejects Windows; the next blocker is the binary itself, which
is M3. `localcode doctor` runs and reports real hardware:

```
system: Windows   architecture: AMD64   python_64bit: true
chip: AMD Ryzen 7 5700G with Radeon Graphics
ram_bytes: 16106127360   cpu_cores: 16
gpus: [{name: "AMD Radeon(TM) Graphics", vendor: amd, integrated: true}]
inference_backends: ["cpu", "vulkan"]
platform_problem: null
```

Note `ram_bytes` is GiB-derived: a "16 GB" DIMM set reports **15 GiB** (16.1e9
bytes), which is the same arithmetic the macOS probe always used. Mapping that
onto the catalog's whole-GB tiers is an M5 decision, deliberately not fudged here.

## Verification actually run on Windows (this PC)

| Check | Command | Result |
|---|---|---|
| New platform suite | `python -m pytest tests/test_windows_platform.py -q` | **38 passed** |
| Platform-touching regression set | `python -m pytest tests/test_windows_platform.py tests/test_config.py tests/test_ui_launch.py tests/test_architecture.py tests/test_models_catalog.py tests/test_model_arg_resolution.py tests/test_comprehensive_cli.py -q` | **130 passed, 1 skipped** (skip: Mach-O presence, M3) |
| Byte-compile | `python -m compileall -q src tests` | clean |
| Repo lint gate | `python -m ruff check src tests` | clean |
| Syntax warnings | `python -W error::SyntaxWarning -c "import localcode.paths, localcode.ui"` | clean |
| Live probes | `python -m localcode doctor` | Windows, Ryzen 7 5700G, 15 GiB, iGPU + Vulkan loader detected |
| Live gate | `python -m localcode` | exits 1 with the missing-binary message, not a platform refusal |

Environment used: Python 3.15 (64-bit), project-local `.venv` with `pytest`,
`httpx`, `rich`, `certifi` (the four imports `tests/conftest.py` needs).

### macOS invariants

* The Darwin branch of `platform_problem()` is the original code, same messages,
  same ordering; only the inputs became parameters. `tests/test_windows_platform.py`
  asserts `14.2 → None`, `12.7 → "too old"`, unparseable → "Could not determine",
  Rosetta, and Intel-Mac messages.
* `state.state_dir("darwin")` / `models_dir` / `run_dir` / `bin_dir` / `lock_dir`
  are asserted against the exact original paths, so a Windows change cannot move
  a Mac's state.
* RAM, model dir, config path, run dir and lock path on macOS resolve to the same
  values as before; `git diff` against `_upstream` (normalised line endings) shows
  only the dispatch edits listed above.
* Not re-run on Apple hardware: no Mac is available here. The macOS guarantees
  rest on injected-branch tests plus the diff review, and must be confirmed by
  the upstream macOS CI job before a release.

## M2 — `llama-server.exe` built and serving on this PC

### Toolchain actually available

| Requirement | This PC |
|---|---|
| MSVC / Visual Studio Build Tools | **absent** (no `vswhere.exe`, no Windows Kits) |
| CMake | absent on PATH → installed `cmake` 4.4.5 wheel into `.venv` |
| Ninja | absent on PATH → installed `ninja` wheel into `.venv` |
| C/C++ compiler | MSYS2 **MinGW-w64 GCC 16.2.0** at `C:\msys64\mingw64\bin` |

So the build ran with **CMake + Ninja + MinGW-w64 GCC**, not MSVC. `scripts/windows/build_llama_server.ps1`
prefers MSVC when `vswhere` reports the C++ workload and falls back to MinGW otherwise;
the MSVC branch is written but **could not be exercised here**. Output is a normal
Windows x64 PE, which is what matters for the port; MSVC remains the profile to use
for release artefacts and for the Vulkan build.

### Build recipe (verified)

```powershell
.venv\Scripts\python -m pip install cmake ninja
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\windows\build_llama_server.ps1
```

Effective configure: `-DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=ON -DGGML_VULKAN=OFF
-DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_CURL=OFF`, MinGW generator
Ninja, `-D_WIN32_WINNT=0x0A00`, and `-static -static-libgcc -static-libstdc++` so the
exe needs no MinGW DLLs.

Two fixes the first build needed:

1. **`_WIN32_WINNT=0x0A00`.** MinGW-w64 hides `CreateFile2` /
   `CREATEFILE2_EXTENDED_PARAMETERS` below the Windows 8 API baseline, and the vendored
   `cpp-httplib` uses both. Without it `httplib.cpp` fails to compile.
2. **Static runtime.** Otherwise every copy of the binary would drag
   `libstdc++-6.dll`/`libgcc_s_seh-1.dll`/`libwinpthread-1.dll` behind it.

Artefacts (`build\windows\llama-cpu\bin`, git-ignored):
`llama-server.exe` 26,355,895 B, `llama-bench.exe`, `llama-cli.exe`,
`version: 1.0.0-dev (build 162, commit 4c8d1200)`, `built with GNU 16.2.0 for Windows AMD64`.

**No OpenMP.** This MSYS2 GCC install has no `libgomp`, so `GGML_OPENMP` is off and ggml
uses its own std::thread pool. That is functional, but it is one reason the thread
numbers below stop scaling at 8; a release build should be MSVC with OpenMP.

### Test model

`Qwen2.5-0.5B-Instruct Q4_K_M` (`qwen2.5-0.5b-instruct-q4_k_m.gguf`, 491,400,032 B /
462.96 MiB, 630.17 M params), downloaded to `build\windows\models` (git-ignored).
All runs: `-ngl 0`, CPU backend only.

### Decode/prefill thread scaling (llama-bench, `-p 512 -n 128 -r 3 -fa 1`)

| threads | pp512 tok/s | tg128 tok/s |
| ---: | ---: | ---: |
| 2 | 197.6 | 64.2 |
| 4 | 356.0 | 92.8 |
| 6 | 373.8 | **99.5** |
| 8 | 516.3 | **99.7** |
| 12 | 522.1 | 84.8 |
| 16 | 574.8 | 65.0 |

Prefill keeps improving to 16 threads; decode peaks at 6–8 and degrades past the 8
physical cores (SMT contention). **M5 default should be `min(physical_cores, 8)`,
not logical cores.** `sysinfo.cpu_info()` already reports both.

### KV cache types without CUDA (measured, flash-attn on)

| KV type (K and V) | Result |
|---|---|
| `f16`, `bf16`, `f8_e4m3` | works |
| `q8_0`, `q4_0`, `q4_1`, `iq4_nl`, `q5_0`, `q5_1` | works |
| `f32` | works via `llama-server`; `llama-bench` rejects it in `-ctk` (bench-side limit only) |
| `turbo2`, `turbo3`, `turbo4` | **asserts as V**: `GGML_ASSERT(ggml_can_mul_mat(a, b))` / `GGML_ASSERT(ggml_nelements(a) == ne0*ne1*ne2)` |
| `turbo2`/`turbo3`/`turbo4` **as K only** (V=`f16` or `q8_0`) | works |

So the TurboQuant CPU claim in the audit holds in the negative direction: the K-side
quantize path exists, the **V-side does not**, and `-ctv turbo*` kills the process at
graph build. Turbo K is also *slower* than f16/q8_0 on this CPU because its dequant
path is scalar:

| K/V | pp512 tok/s | tg128 tok/s |
| --- | ---: | ---: |
| f16 / f16 | 572.6 | 99.3 |
| q8_0 / q8_0 | 390.4 | 99.4 |
| q4_0 / q4_0 | 363.5 | 98.9 |
| turbo3 / f16 | 149.8 | 89.3 |
| turbo3 / q8_0 | 139.0 | 83.5 |
| turbo2 / f16 | 169.4 | 85.8 |
| turbo4 / f16 | 164.9 | 79.2 |

**Quantized V requires flash-attn**: with `-fa 0`, `f16` is the only accepted type and
the server says `quantized V cache requires flash_attn to be enabled`.

### Server: load time, RSS, context ladder

`scripts/windows/measure_m2.ps1` starts the server on loopback, waits for `/health`,
records the working set, sends one `/v1/chat/completions` request, and records the
working set again. Raw output: `build/windows/m2-f16.txt`, `m2-q8_0.txt`.

| ctx | load s | RSS after load (f16) | RSS after load (q8_0) |
| ---: | ---: | ---: | ---: |
| 2048 | 0.9–1.0 | 488 MiB | 485 MiB |
| 4096 | 0.9 | 513 MiB | 498 MiB |
| 8192 | 0.9 | 560 MiB | 523 MiB |
| 16384 | 1.0 | 657 MiB | 574 MiB |

KV cost on this model (24 layers, 2 KV heads × 64, GQA): **≈12.4 KiB/token f16** and
**≈6.2 KiB/token q8_0**, which matches the 169 MiB vs 89 MiB growth from 2k to 16k.
Load time is flat at ≈0.9 s and is dominated by the mmap'd weights, not the KV size.
**M5 needs this per-model formula (`2 × n_kv_heads × head_dim × layers × bytes`), not a
hardcoded context constant.**

### End-to-end launch with the app's own flag family

Server started with `--jinja --load-mode mmap -ngl 0 --flash-attn off
--cache-type-k f16 --cache-type-v f16 --cache-reuse 256 --ctx-checkpoints 0` — i.e. the
flags `runtime.py` builds for a CPU tier:

* ready in **0.5 s**;
* `POST /v1/chat/completions` returned a valid completion (`"Hello!"`, 36 prompt / 3 completion tokens);
* server timings: **508.9 tok/s prompt, ≈134 tok/s predicted**;
* `--jinja`, `--load-mode`, `--cache-reuse`, `--ctx-checkpoints`, `--lookup-cache-dynamic`,
  `--fit`, `--metrics`, `--slots`, `--no-webui` all exist in this binary — the fork's
  server flags survived the Windows build.

Log note: `warning: no usable GPU found, --gpu-layers option will be ignored` is expected
for a CPU-only build that is passed `-ngl 0`; it is not an error.

### Problems found while building (not fixed in M2)

1. **MSVC path unverified** — no Visual Studio here, and the Vulkan profile needs MSVC +
   Vulkan SDK, so `-Backend vulkan` refuses on the MinGW toolchain by design.
2. **No OpenMP in this GCC** — release builds should use MSVC for OpenMP.
3. **`src/localcode/runtime.py:562` hardcodes `/tmp/localcode-lookup.bin`** for
   `--lookup-cache-dynamic`. On Windows that path does not exist, so enabling lookup
   decoding will fail. It belongs in `plat.run_dir()`; scheduled with M4 (launch path).
4. **No Windows release asset**: `bootstrap.py` downloads
   `llama-server-{platform}` from GitHub Releases, and no `win32-x64` asset exists
   upstream. Packaging the built exe (or publishing our own asset) is M7.
5. TurboQuant V-cache is unusable on CPU (see above); `fit.py`/recommendations must not
   offer `-ctv turbo*` for the CPU tier.

## M3 — `localcode-ui.exe` built, TUI driven, app installed

### Build recipe (verified)

The UI is the branded opencode fork at `bbbeb91b34b2ecf4eb68da1ddcc31c47baf23e62`,
checked out under `build/windows/opencode` (git-ignored). Built with the Bun that
ships on this PC (1.4.2):

```powershell
cd build\windows\opencode
bun install --frozen-lockfile --ignore-scripts          # 1581 packages
cd packages\cli
$env:OPENCODE_VERSION = "0.5.43"
$env:OPENCODE_TARGET  = "windows-x64"
bun run script/build.ts --single --skip-install --skip-web-ui
```

The target string is **`windows-x64`**, not `win32-x64`: the fork names the output
`${binary}-${target}`, so anything else produces a directory `bootstrap`/launch never
looks in. Result: `dist/cli-windows-x64/bin/localcode.exe`, 133,059,584 B, PE32+
x86-64, `--version` → `localcode v0.5.43`. Copied verbatim to
`src/localcode/bin/localcode-ui.exe`, which is the path `ui/ui_binary_path()` resolves
on Windows.

### `/tmp` lookup cache (the hardcoded path, fixed)

`runtime.py` used to emit `--lookup-cache-dynamic /tmp/localcode-lookup.bin`, a path
that does not exist on Windows. The path now comes from the platform seam,
`localcode.platform.state.lookup_cache_path()`:

| Platform | Path |
|---|---|
| macOS / Linux | `/tmp/localcode-lookup.bin` (byte-identical to before) |
| Windows | `%LOCALAPPDATA%\LocalCode\run\localcode-lookup.bin` |

Tests: `tests/test_windows_platform.py` pins all three branches;
`tests/test_runtime.py` asserts the emitted argv uses the seam value rather than a
literal, so the macOS path can never drift silently.

### Windows launch-path fixes (what the TUI needed to start at all)

These were the M4 items that turned out to be M3 enablers; each is a platform
dispatch, so the macOS path is unchanged.

| File | Change |
|---|---|
| `platform/locks.py` | New. Single-instance lock via `msvcrt.locking` on Windows, `fcntl.flock` elsewhere. |
| `platform/procs.py` | New. Liveness via `OpenProcess`/`GetExitCodeProcess` on Windows (`os.getppid()` is unreliable there — a probe printed `ppid=15776` for a real parent of `10448`), `os.kill(pid, 0)` elsewhere. |
| `ui/supervisor.py` | Uses both helpers; `SIGHUP` handlers and `bye(signal.SIGTERM, None)` are guarded (`hasattr(signal, "SIGHUP")`, `if frame is not None`). |
| `ui/launch.py`, `ui/process_guard.py` | `SIGHUP` guarded; `pass_fds` / `start_new_session` (POSIX-only kwargs) only passed on POSIX. |
| `setup.py`, `pyproject.toml` | Packaging made platform-aware — see *Install* below. |

Checks run after these edits: `pytest tests/test_windows_platform.py tests/test_runtime.py`
→ **120 passed**, `ruff check src tests` clean, `compileall` clean.

### TUI evidence on this PC (installed copy, not the source tree)

`localcode --model qwen2.5-0.5b-instruct-q4_k_m` (launched through the installed
launcher, i.e. the bundled `localcode-ui.exe` + the M2 `llama-server.exe`):

* supervisor log: `started model process guard`, `context per slot 32768 (total 32768, slots 1)`, `ready`;
* `llama-server.exe` listening on loopback, two `localcode-ui.exe` renderer processes live;
* prompt submitted → rendered reply **“Hello, World!”**, footer
  `Completed in 20.2s · 20.1 s to first token · 144 tok/s prompt`;
* server log for the same turn: `total time = 20130.95 ms / 2889 tokens`, `eval time = 86.37 ms / 5 tokens` —
  decode is slow because the test model is 0.5 B on a CPU-only build and the first
  turn pays the instruction/tool-context cost; the architecture works, the numbers
  are not a performance claim.

### Real tool call (agent loop, not just chat)

Launched the installed app from a scratch directory
(`build/windows/m3-scratch`, empty at start) and asked for a file write. The agent
loop did run and the file did land on disk:

* TUI rendered the tool call `Write ~/absolute-proof.txt  1 absolute write works` and the
  turn finished with `Completed in …`;
* on disk: `build/windows/m3-scratch/absolute-proof.txt`, **20 B**, contents
  `absolute write works` (no trailing newline), sha256
  `0a0df58d8886e5ec34602a5ba2d77877d88bee64b9de1f437ecb821a99c9341a`;
* the runtime also ran its post-write check nudge (one read round-trip), i.e. the
  plugin's verification path is alive on Windows too.

**Finding — path anchoring.** The 0.5 B test model repeatedly chose `~/<name>` when
asked for "a file in this folder" (twice: `~/proof.txt`, `~/scratch-proof.txt`), and
the runtime resolved `~` to the real home directory — those writes landed in
`C:\Users\USER\`, outside the project and outside the TUI's displayed project root
(`~/Desktop/locacode/build/windows/m3-scratch`). Nothing prompted for the
out-of-project write even though `config.toml` sets `jail_to_project = true`; that
key is the Python side's, and the runtime's own `permissions` list in `ui/launch.py`
has no rule for plain out-of-project edits. Repeating the request with an explicit
absolute path put the file where asked. Both stray home files were deleted after the
test. **Fixed later in M3** — see *Out-of-project writes now ask first* below.

### Shell tool executed (agent loop)

Same installed app, same scratch directory. Asked the agent to run a shell command
without a working directory argument; the TUI rendered the call and the command's real
output:

```
┃ Run echo shell-exec-ok
shell-exec-ok
Completed in 4.0s · 26.6 tok/s · 0.4 s to first token
```

So `shell` is not just plumbed: process spawn, capture and the tool result round-trip
work on Windows. A first attempt passed `workdir = C:\temp\localcode-agent` (a path the
model invented) and the tool failed with `Working directory does not exist: …` — correct
validation, and it is *not* an app path bug. A second attempt passed the UI's schema
label `project directory` verbatim as `workdir` and failed the same way; the 0.5 B model
copies strings out of its tool schema, so prompts for it must give absolute paths or
`"."`. Separately, running a command with an external working directory raised
`Permission required ← Access external directory C:/…` before anything executed.

### Windows app entry points (double-click to open)

A terminal TUI is awkward to start on Windows, so `build/windows/install-app.ps1`
installs per-user app entry points (no admin rights, re-runnable):

| Item | Path |
| --- | --- |
| Launcher | `%LOCALAPPDATA%\LocalCode\bin\localcode-open.cmd` |
| Icon (6 sizes, 16-256 px, PNG entries) | `%LOCALAPPDATA%\LocalCode\localcode.ico` |
| Desktop shortcut | `%USERPROFILE%\Desktop\LocalCode.lnk` |
| Start Menu shortcut | `…\Start Menu\Programs\LocalCode.lnk` |
| Explorer context menu | `HKCU\Software\Classes\Directory[\Background]\shell\LocalCode` → "Open LocalCode here" |

The launcher takes an optional folder (`"%V%"` for the context menu, `"%1"` for a
right-clicked folder). With no folder it asks in the console:

```
Folder to open [C:\Users\USER\Desktop\locacode\build\windows\m3-scratch]:
```

Enter keeps the remembered folder (`%LOCALAPPDATA%\LocalCode\last-project.txt`). It then
opens Windows Terminal at that folder running `localcode --model <the one installed
model>`; if `wt.exe` is missing it falls back to `cmd /k` in a plain console. The model
argument is baked in at install time only when exactly one `.gguf` is installed.

Two bugs found while building it, both fixed:

1. A GUI `FolderBrowserDialog` **returned OK with `C:\Users\USER\Desktop` instantly and
   showed no window** on this machine, so a double-click would have silently opened the
   wrong folder. Replaced with the console prompt above, which is verifiable.
2. The first picker version was an inline `powershell -Command "…ShowDialog()…"` inside a
   batch `for /f`; the `)` closed the for block, so the branch exited 0 and did nothing.
   The remaining scripts keep PowerShell in their own files for that reason.

Verified on this PC: the icon parses as 6 PNG entries; the shortcut's target and icon
resolve; launching the launcher with a typed folder created a Windows Terminal tab and a
new session whose `session_v2.directory` is exactly
`C:/Users/USER/Desktop/locacode/build/windows/m3-scratch`, and `last-project.txt` holds
that path; the context-menu command string is
`"…\localcode-open.cmd" "%V%"`. The `wt.exe`-missing fallback was not exercised (Windows
Terminal is present).

### Out-of-project writes now ask first (fixed)

The *path anchoring* finding above was a real permission bug: `Write ~/name` from
`build/windows/m3-scratch` succeeded with no prompt. Cause: `C:\Users\USER` contains a
dot-git directory, so the runtime's `Project.root` walk resolves the repository
to the whole home folder; `file-access.ts` then treats every home path as an internal
edit and never calls its external-directory authorisation. The launcher's rule list had
nothing for that case.

Fix, in `src/localcode/ui/launch.py::_outside_project_rules()`, appended last to the
`permissions` list written into the session config:

```python
{"action": "edit", "resource": "../*", "effect": "ask"},
{"action": "read", "resource": "../*", "effect": "ask"},
```

Internal paths are reported relative to the launch directory, so `../*` is exactly
“above the folder this session was started in”; the runtime resolves permissions with
the last matching rule, so these win over the earlier allows. Nothing in the 133 MB
`localcode-ui.exe` had to be rebuilt. Verified on the installed app:
`Write C:\Users\USER\out-of-project.txt` now stops at
`Permission required → Edit ~/out-of-project.txt` with *Allow once / Always allow /
Reject*, and the file is not written while the dialog is unanswered (an unapproved write
to `C:\Users\Public\pc-test.txt` likewise never appeared). Tests:
tests/test_ui_launch.py::test_write_config_asks_above_the_launch_directory plus the
updated rule-set assertions; `python -m pytest tests/test_ui_launch.py` → 35 passed,
`python -m ruff check src tests` → clean. The rule is platform-neutral (macOS users with
a repository above their launch folder had the same silent write), so macOS behaviour
changes only in that one case.

### Install on this PC

The macOS wheel config was the blocker: `bdist_wheel plat_name` was pinned to
`macosx_13_0_arm64` unconditionally and `package_data` listed only the extension-less
binaries, so a Windows install would have shipped no executable at all. Fixed:

* `plat_name` is `macosx_13_0_arm64` on darwin, `win_amd64` on win32, default elsewhere;
* `package_data` / `package-data` now list `bin/llama-server.exe` and `bin/localcode-ui.exe`;
* `CustomBuildPy` copies whichever of the four names exist.

Resulting wheel: `localcode-0.5.43rc14-py3-none-win_amd64.whl` (67 MB; it contains
`localcode/bin/llama-server.exe` 26,355,895 B and `localcode/bin/localcode-ui.exe`
133,059,584 B, plus `ui/plugin/*.ts`).

Installed per-user, no admin rights:

```powershell
$app = "$env:LOCALAPPDATA\LocalCode\app"
& "$env:LOCALAPPDATA\Python\pythoncore-3.15-64\python.exe" -m venv $app
& "$app\Scripts\python.exe" -m pip install localcode-0.5.43rc14-py3-none-win_amd64.whl
```

`%LOCALAPPDATA%\LocalCode\bin\localcode.cmd` (and `lc.cmd`) call the venv's console
script, and that directory was appended to the **user** `PATH`, so `localcode` works
from a fresh terminal. Verified from a shell with only registry `PATH` values:
`localcode --version` → `0.5.43rc14`; `localcode doctor` → Windows/AMD64, Ryzen 7
5700G, 15 GiB, iGPU + Vulkan, `platform_problem: null`,
`localcode_on_path: %LOCALAPPDATA%\LocalCode\bin\localcode.CMD`, one model found in
`%LOCALAPPDATA%\LocalCode\models`.

Rebuilding it: `python -m pip wheel --no-deps -w build/windows/dist .` from the repo
root with `src/localcode/bin/{llama-server,localcode-ui}.exe` present.

### M3 gaps (recorded, not fixed)

1. **The splash tagline still says “On your Mac.”** — it is a string inside the built
   `localcode-ui.exe`, so changing it means a fork rebuild. It also prints
   “Preparing this model’s instructions and tools on your Mac.” while a turn warms up.
2. **No `win32-x64` release asset** — `bootstrap.download_turboquant_binary()` still
   knows only macos-arm64/linux-x86_64 and refuses Windows. The installed wheel ships
   the exe, so nothing downloads; publishing an asset is M7.
3. Two tool families were exercised: `write` and `shell`. No multi-file edit was run. The 0.5 B test model also cannot be trusted to choose a
   path on its own (see *path anchoring* above), so tool quality was not measured —
   only tool plumbing.
4. The other ~80 upstream test modules are still unrun on Windows.

## Known gaps left by M0/M1 (by design)

1. `ui/supervisor.py` still uses `fcntl.flock`, `SIGHUP`, `start_new_session` and
   POSIX kill semantics. It cannot start on Windows yet — that is M4 (Job Objects
   plus a Windows single-instance lock). M1 changed only its paths.
2. `diagnostics.service_report()` reports `model_processes: null` on Windows
   because there is no `ps`; process enumeration lands with M4.
3. No `llama-server.exe` or `localcode-ui.exe` in this tree, so no inference and
   no TUI. M2 and M3 respectively.
4. Vulkan is *detected*, not proven: `vulkan-1.dll` present plus an AMD adapter.
   Whether a Voyager/Vulkan build loads a model stably on this iGPU is an M2
   measurement, and CPU remains the default backend either way.
5. Packaging is still macOS-shaped (`setup.py` `plat_name`, classifiers). M7.
6. The other ~80 upstream test modules were not run on Windows; many exercise
   macOS-only features (Metal selection, `pmset`, voice, `ps`, POSIX permissions).
   Running and triaging the full suite is part of M3/M4 once a server exists.

## Next: M4

Job Objects, teardown/cancel, console control events, and process enumeration for
`diagnostics.service_report()` (still `model_processes: null` on Windows). The
single-instance lock and process liveness helpers landed early in M3 because the TUI
could not start without them.

The M2 KV/thread numbers above are the input for M5's `fit.py` recalibration.

## Reproduce

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install pytest httpx rich certifi ruff
$env:PYTHONPATH = "src"
.venv\Scripts\python -m pytest tests/test_windows_platform.py -q
.venv\Scripts\python -m localcode doctor

# M2: build the inference server (CPU profile) and measure it
.venv\Scripts\python -m pip install cmake ninja
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\windows\build_llama_server.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\windows\measure_m2.ps1 `
  -Model build\windows\models\qwen2.5-0.5b-instruct-q4_k_m.gguf -KvType q8_0
```

The test model is not committed; fetch it with:

```bash
curl -fL -o build/windows/models/qwen2.5-0.5b-instruct-q4_k_m.gguf \
  https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/qwen2.5-0.5b-instruct-q4_k_m.gguf
```
