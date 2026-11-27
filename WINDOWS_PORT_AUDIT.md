# LocalCode → Windows 10/11 Port — Phase 1 Audit

**Audited source:** `https://github.com/mjwsolo/localcode` @ `1ca053d0c62417b09abde164e5c9938938b9aaaa` (main, 2026-11-26), package version `0.5.43rc14`, Apache-2.0.
**Local read-only reference clone:** `_upstream/` (blobless clone, `src/localcode/bin` excluded — the prebuilt Mach-O binaries are not needed for the audit).
**Target machine:** Windows 10/11 x64, Ryzen 7 5700G (8C/16T, Zen 3), 16 GB DDR4, integrated Radeon Vega graphics, no CUDA.
**Status:** Phase 1 only. **No application source was modified.** This document is the gate for Phase 2.

---

## Executive summary

LocalCode is **not** a Python agent. It is a thin Python launcher + supervisor wrapped around two compiled artifacts:

1. `llama-server` — a patched llama.cpp fork (TurboQuant KV cache, `llama-cpp-turboquant/`), shipped as a Mach-O arm64 binary.
2. `localcode-ui` — a 100 MB Bun-compiled binary of a **fork of opencode v2** (`mjwsolo/opencode`), which contains the entire TUI, the agent loop, the tool implementations, the permission system, and the shell runner.

That split decides the port:

* The **Python half** (launcher, supervisor, model catalog, downloads, RAM/KV budget, control API) is ~26k lines of mostly portable code with a bounded set of macOS syscalls to replace. This is a straightforward, low-risk port.
* The **compiled half** must be **rebuilt for Windows x64**. This is feasible: the pinned opencode fork already ships Windows support (PowerShell shell-scan tests, a Rust `process-daemon` with `windows.rs`, `node-pty` / `@parcel/watcher` / `ffi-rs` win32 binaries, and `OPENCODE_TARGET=win32-x64` in `packages/cli/script/build.ts`). The llama.cpp fork must likewise be rebuilt with CMake for MSVC/CPU and optionally Vulkan.
* The **macOS-only intelligence** (Metal working-set budgeting, jetsam memory limits, `pmset` thermal, `vm_stat` pressure, `sysctl` RAM) has *no direct* Windows equivalent and must be re-derived from Windows APIs, not faked. Some optimisation work (Metal kernels, precompiled shaders, unified-memory headroom) is simply **not recoverable** on this hardware and must be documented as a performance limitation, not hidden.

**Verdict:** the port is viable and should preserve the architecture. Recommended shape: a fork tree with a `localcode/platform/` compatibility layer, two rebuilt native artifacts, CPU-first inference with optional Vulkan, and a Windows-native process/sandbox model built on **Job Objects**. No CUDA, no Ollama, no cloud AI, no Metal emulation.

**Biggest risks:** (1) TurboQuant KV types on CPU/Vulkan are unproven and partially unimplemented per-backend; (2) Windows model fit must be recalibrated (no unified memory — 16 GB must host Windows + weights + KV); (3) `localcode-ui` build reproducibility for win32-x64 at the pinned commit; (4) process teardown without `killpg`.

---

## 1. Existing architecture

### 1.1 Process model

```
localcode (Python CLI, src/localcode/entrypoint.py)
   └─ ui/launch.py: pick ports, mint 2 secrets, spawn supervisor
        ├─ Supervisor (python -m localcode.ui.supervisor)  control :8323+
        │     ├─ owns llama-server (llama-cpp-turboquant fork)  inference :8123+
        │     │     └─ GGUF weights on disk
        │     └─ control API: /catalog /quants /status /server /select /cancel
        │         /progress /bench /decision /voice/*
        └─ Frontend: localcode-ui (opencode v2 fork, Bun-compiled)
              ├─ loads src/localcode/ui/plugin (TS): server.ts, localcode.ts,
              │     tui.ts, modes.ts, context.ts, rpc.ts, vision.ts
              ├─ talks OpenAI-compatible HTTP to 127.0.0.1:<model port>/v1
              └─ runs tools (read/edit/write/glob/grep/bash/todowrite/web/MCP)
```

* Everything binds `127.0.0.1`. Model port `8123+`, control port `8323+`, both with a per-session token (`X-LocalCode-Token`) and a `--api-key` on the model server (`ui/auth.py`, `ui/server_cmd.py`).
* One supervisor per machine; a second terminal **attaches** to the running server (`ui/ports.find_running`, `launch.attach`).
* A `ui/gateway.py` byte-relay exposes the movable OpenAI-compatible port in front of the authenticated server.

### 1.2 Entry points and module map

| File | Lines / size | Role |
|---|---:|---|
| `src/localcode/entrypoint.py` | 101 | CLI: `doctor`, `decide`, `api`, `bench`, `mcp`, default UI launch; **hard-blocks non-Apple-Silicon** |
| `src/localcode/ui/launch.py` | 623 | port choice, secrets, supervisor spawn, readiness poll, frontend spawn, attach |
| `src/localcode/ui/supervisor.py` | 1 785 | owns `llama-server`, model picker API, model switching, downloads, shutdown |
| `src/localcode/ui/server_cmd.py` | 239 | builds the exact `llama-server` argv for this machine (ctx ladder, KV types, reasoning, mmproj, warm-up) |
| `src/localcode/runtime.py` | 2 566 | `LocalCodeRuntimeGateway`: llama-server argv builder, RAM/KV/ctx budgeting, GGUF header parsing, streaming chat client incl. `tool_calls`, stream-death circuit breaker |
| `src/localcode/models_catalog.py` | 1 328 | 12 model families, 169 quant options, drafters, mmproj, `recommend()` |
| `src/localcode/bootstrap.py` | 1 173 | background download manager, resume, integrity, binary discovery |
| `src/localcode/fit.py` | 124 | “does this model fit this Mac” (Metal working set + measured runtime overhead) |
| `src/localcode/memory_guard.py` | 12 KB | macOS VM-pressure monitor + jetsam memory limit (both Darwin-gated) |
| `src/localcode/thermal.py` | 6 KB | `pmset -g therm` advisory throttling |
| `src/localcode/performance.py` | 25 KB | machine profile, presets, Metal unlock via `osascript` + sudo |
| `src/localcode/voice.py`, `voice_live.py` | 40 KB + 8 KB | whisper.cpp (Metal), macOS `say`, Piper — Darwin-gated |
| `src/localcode/ui/plugin/localcode.ts` | 1 061 | completion-discipline engine (gates) |
| `src/localcode/ui/plugin/server.ts` | 16 KB | wires engine to opencode v2 hooks; registers `todowrite` |
| `src/localcode/ui/plugin/modes.ts` | 21 KB | `/mode`, `/decide`, `/server` UI commands; **uses `pbcopy`** |
| `packages/cli` (in fork) | — | opencode v2 runtime: agent loop, tools, permissions, shell |

### 1.3 The agent loop and where tools live

The loop is **inside the opencode v2 fork**, not in this repository. What this repository contributes is the *discipline layer* (`ui/plugin/localcode.ts`) attached through `server.ts` hooks:

* **Plan first** — planning rule injected into the system prompt; the plugin's own `todowrite` tool is the checklist.
* **Open-todo gate** — on `session.idle` with open items, prompt the session to continue (max 15 continuations, stops after 3 no-progress rounds).
* **Build-verification gate** — when files changed, run the project's own typecheck/build/test and feed failures back (3×). Opt-in via `LOCALCODE_AUTO_CHECK=1` because it executes repo code outside the permission system.
* **Stub audit** — scan changed files for `TODO`/`FIXME`/placeholder bodies.
* **Bash guard** — refuse foreground servers (`npm run dev`, `vite`, `python -m http.server`, …) that would block the session.
* **Plateau breaker** — round accounting via `step-finish`, progress = new edit revision / first-or-improved check / new failure signature / todo completion; nudge at 6 no-progress rounds, stop at 14; separate counter for repeated identical check failures (3 → diagnose, 8 → stop).
* **Context shaping** — workspace snapshot on first turn, change report on later turns, old tool-output pruning, compaction guidance.

Tool implementations (`read`, `write`, `edit`, `glob`, `grep`, `bash`, `apply_patch`, `websearch`, `webfetch`, MCP) and the **permission system** (`packages/core/src/permission*.ts`, `packages/core/src/shell/*`, `packages/tui/src/routes/session/permission.tsx`) are opencode code and therefore ship with the binary.

`runtime.py` also contains a **complete Python OpenAI-compatible streaming client with tool-call assembly** (`chat_once`, `tool_calls` accumulation around lines 1402–2560) used by `bench`, `decide` and the evals — a useful, already-portable path that does not depend on the UI binary.

### 1.4 Model and inference layer

* `models_catalog.py`: 12 families (Gemma 4, Qwen 3.6/3.8, Inkling 2, North-Mini-Code, Flint, Muse Glimmer, DiffusionGemma, OpenJev, Kolibri, DeepSeek V4 Flash), 169 quant options, each with HF repo, filename, shards, size, drafter and mmproj sidecars.
* `fit.py` + `models_catalog.recommend()`: capability-ranked recommendation constrained by whether files + measured runtime overhead fit the GPU working set.
* `server_cmd.py` / `runtime.llama_server_command()`: builds the launch command — ctx from a RAM ladder and the KV budget, `-ngl`, `--load-mode mmap`, `--flash-attn`, `--cache-type-k/v` (default `q8_0`/`q8_0`, TurboQuant options), `--cache-reuse`, speculative decoding (vendor drafter, MTP head, n-gram), `--mmproj`, `--slot-save-path` warm-up, `--reasoning off` policy per model family.
* Downloads: `bootstrap.py` (2 parallel, FIFO queue, cancel, resume) + `transfer.py` (HTTP range resume) + `hf_quants.py` (24 h quant-listing cache) + `split_gguf.py` (multi-shard GGUFs).
* Memory management: `memory_guard.py` (macOS pressure → SIGTERM the server, jetsam limit), `server_manager.py` (PID file, reconcile stale PIDs, stuck-server marker), KV-cap tests (`tests/test_kv_cap.py`).

### 1.5 State layout

| Path | Contents |
|---|---|
| `<project>/.localcode/` | `events.jsonl`, session/notebook scratch, error log, pressure-kill marker; drops a `.gitignore` (`*`) |
| `~/.localcode/` | `config.toml`, `models`-related state, server PID, stuck-server marker |
| `~/.local/share/localcode/` | model downloads, manually dropped binaries |
| `~/.local/share/localcode-agent/run/` | supervisor log, `auth.json`, `server-port.json`, per-session config JSON, warm-up slot files |

### 1.6 Build, packaging, tests

* `pyproject.toml`: `requires-python>=3.10`, classifiers **MacOS only**, `voice` deps marked `sys_platform=='darwin'`, `huggingface_hub`, `hf_xet`, `httpx`, `rich`.
* `setup.py`: `bdist_wheel` forced to `macosx_13_0_arm64`; copies `llama-server` and `localcode-ui` into the wheel; Cython optional.
* `MANIFEST.in` + `package-data` ship `bin/llama-server`, `bin/localcode-ui`, `bin/ggml-metal-*.bundle` (two ~26 MB Metal bundles).
* `scripts/build_ui_binary.sh`: clones `mjwsolo/opencode` at `ui/FORK_COMMIT` (`bbbeb91…`), applies `patches/ui/*.patch` (currently empty), `bun install`, builds `packages/cli` with `--single --skip-web-ui`, asserts `arm64`, <100 MiB, and a path-hygiene check.
* `llama-cpp-turboquant/`: upstream llama.cpp master (`patches/PINNED_UPSTREAM` `6792507…`) + `patches/0001-turboquant.patch` (2.3 MB) and 7 other patches. `PATCHES.md` documents the delta.
* Tests: **83 pytest modules** (~46 KB `test_runtime.py`, 34 KB `plateau.test.ts`), plus `tests/ui/*.test.ts` (TS units for the plugin), `tests/e2e` (opencode journey snapshots), `evals/` (40+ task suite with a model gate). CI is `ubuntu-latest` + `macos-15`/`macos-26`/`macos-15-intel` only — **no Windows job exists**.

---

## 2. macOS-only components

| # | Component | Where | Why it is macOS-only | Windows consequence |
|---|---|---|---|---|
| 1 | `llama-server` Mach-O arm64 | `src/localcode/bin/llama-server` (25 MB) | built for Apple Silicon | cannot execute; must rebuild |
| 2 | `localcode-ui` Mach-O arm64 | `src/localcode/bin/localcode-ui` (103 MB) | Bun single-file build for darwin-arm64 | cannot execute; must rebuild |
| 3 | Metal kernel bundles | `bin/ggml-metal-*.bundle` (2 × 26 MB) | Metal shader libraries | irrelevant; remove from Windows artifact |
| 4 | Platform gate | `diagnostics.platform_problem()` (lines 21–33), `ui.platform_supported()`, `entrypoint._unsupported_platform_message()` | refuses anything but Darwin/arm64 | **app exits immediately on Windows** — first thing to fix |
| 5 | RAM probe | `models_catalog._system_ram_gb` (Darwin `sysctl hw.memsize`, else `/proc/meminfo`, else 16), `runtime._system_ram_gb` (`/usr/sbin/sysctl`), `fit._physical_ram_gb`, `events.py` (sysctl block), `recommendations.py` | no Windows branch → silently reports **16 GB** on any Windows box | fits coincide on this PC by luck; wrong on 8/32 GB machines |
| 6 | GPU working set | `fit.py` (`MTLCreateSystemDefaultDevice`, `recommendedMaxWorkingSetSize`, 2/3–3/4 fractions) | unified memory / Metal budget model | no Metal; needs a Windows budget model (shared VRAM + CPU RSS) |
| 7 | VM pressure monitor | `memory_guard.py` (`sysctl kern.memorystatus_vm_pressure_level`, 500 ms poll) | Darwin-only by design (`return` early otherwise) | no pressure signal → server never backs off; needs Windows equivalent |
| 8 | jetsam memory limit | `memory_guard.set_jetsam_highwater` (`memorystatus_control`, syscall 440) | Apple kernel ABI | must become Job Object limits / working-set watchdog |
| 9 | Thermal throttle | `thermal.py` (`pmset -g therm`), `bench.py` (`pmset -g batt`) | macOS power management | returns "nominal" everywhere → advisory only, fine, but bench loses data |
| 10 | Metal unlock / sudo | `performance.py` (`iogpu.wired_limit_mb`, `osascript` admin prompt, launchd plist) | raises the 16 GB Mac's GPU wiring limit | no equivalent, no elevation path; must be a no-op |
| 11 | Process group teardown | `process_guard.spawn_owned` (`pass_fds=`, `start_new_session=True`), `server_manager` (`os.killpg`, SIGKILL semantics), `bench.py` (`os.killpg`), `ui/launch.py` + `supervisor.py` (`SIGHUP`), `main` handlers | POSIX process groups, fd passing, SIGHUP | `pass_fds` unsupported, no `killpg`, no `SIGHUP` attribute → **crash at import/teardown**; orphaned `llama-server` holding the port and GBs of RAM |
| 12 | Clipboard | `ui/plugin/modes.ts:318` `Bun.spawn(["pbcopy"])` | macOS clipboard | copy command silently fails on Windows |
| 13 | Voice I/O | `voice.py` (Darwin gate, `say`, `afplay`), `voice_live.py`, `supervisor` voice venv (`bin/pip`, `ffmpeg -f avfoundation`) | Whisper.cpp Metal build, macOS `say`/TCC mic prompt | voice unavailable; UI affordances must degrade, not error |
| 14 | Wheel platform | `setup.py` `plat_name = macosx_13_0_arm64`, classifiers, `bin/*.dylib` package data | declares an Apple-only wheel | `pip install` refuses or produces a broken install |
| 15 | Shell assumptions in plugin | `localcode.ts` `PROG`/`SERVER_CMD`/`BACKGROUNDED` regexes, `projectCheck()` (`.venv/bin/python`, `python3`), `pbcopy`, `sep`/`relative` path logic | POSIX shell + POSIX paths | foreground-server guard misses PowerShell forms; check-runner looks for `.venv/bin/python` not `.venv\Scripts\python.exe` |
| 16 | Build tooling | `scripts/*.sh` (`shasum`, `otool`, `file | grep arm64`, `stat -f`), `dev/verify_models.sh`, `scripts/build_metallibs.py` | bash + macOS binutils | need PowerShell/`.ps1` equivalents |
| 17 | CI | `.github/workflows/*.yml` (macos runners, arm64 assertions, static-link assertions against `/opt/homebrew`) | Apple matrix | no Windows coverage today |

---

## 3. Windows compatibility problems

Ordered by “blocks launch” → “degrades experience”.

### 3.1 Install and launch
* `setup.py` pins `macosx_13_0_arm64`, so no Windows wheel can be produced or installed as-is; `MANIFEST.in` ships arm64 binaries.
* `entrypoint.main()` calls `platform_supported()` → exits with *“this release runs on Apple silicon Macs”*. `ui/__init__.ui_binary_path()` also expects a file literally named `localcode-ui` (no `.exe`), so a Windows build needs `.exe` resolution plus `PATHEXT` handling.
* Paths default to `~/.local/share/...` on Windows (`Path.home()` works but yields `C:\Users\<u>\.local\share\...`), and `os.chmod(0o700)` is a near-no-op — acceptable, but ACLs are not tightened, so “owner-only” privacy for prompts/transcripts is **not** delivered by the current code.
* Antivirus/SmartScreen will inspect two freshly-built unsigned executables; expect first-run delay and possible quarantine.

### 3.2 Process and signal management
* `process_guard.spawn_owned` passes `pass_fds` and `start_new_session`; `os.read(sys.stdin.fileno(), 1)` as an owner lease is a POSIX pipe trick. On Windows `subprocess` rejects `pass_fds` outright.
* `signal.SIGHUP` does not exist on Windows → `AttributeError` in `launch.main`’s handler loop, `supervisor`’s `bye`, and `process_guard`.
* `os.kill(pid, 0)` semantics differ (no “probe only”); `os.killpg`/`os.getpgid` do not exist. `server_manager` reconciles stale PIDs and force-kills — that logic must move to **Job Objects** (`CreateJobObject` + `AssignProcessToJobObject` + `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`), which is also the only reliable way to guarantee the ~9 GB `llama-server` dies with the supervisor (including on supervisor crash).
* Console control events (`CTRL_C_EVENT`, `CTRL_BREAK_EVENT`, `CTRL_CLOSE_EVENT`) replace SIGINT/SIGTERM and only arrive in a console-attached process group.
* `subprocess.Popen(..., start_new_session=True)` in `bench.py` must become `CREATE_NEW_PROCESS_GROUP`.

### 3.3 Hardware and memory probing
* `sysctl hw.memsize` → `GlobalMemoryStatusEx` (ctypes) or `wmic`/CIM (`Win32_ComputerSystem.TotalPhysicalMemory`).
* `vm_stat` → `GetProcessMemoryInfo` / `QueryWorkingSetEx` per process, or Job Object accounting; “system pressure” has no direct API — use committed-bytes headroom (`ullTotalPageFile - ullAvailPageFile`) as the proxy.
* Windows itself consumes 3–5 GB at idle; the `fit.py` model (“2/3 of RAM is usable for the model”) is **wrong** on a 16 GB Windows box and must be recalibrated — otherwise the picker will recommend a 10.5 GB MoE that leaves Windows and the agent no room.
* Integrated Radeon: `AdapterRAM` in WMI is capped/unreliable for iGPUs, and Vulkan memory is *shared* with system RAM — VRAM probing must not be treated as free RAM. Detect the adapter (`Win32_VideoController`), detect Vulkan support, but budget against **system RAM**.

### 3.4 Inference backend
* The shipped command is Mac-tuned: `-ngl 999`, `--load-mode mmap`, `--flash-attn on`, `--cache-type-k/v q8_0`. With no GPU backend, `-ngl 999` is harmless but `--flash-attn on` is enabled *because* `ngl>0` (`runtime.py:482-483`), and CPU quantized flash attention has narrower type support.
* `--load-mode mmap` on Windows is fine but interacts with **file locking**: a loaded `.gguf` cannot be replaced/deleted; “unload and switch model” must close the server first (already the design) and retry on `ERROR_SHARING_VIOLATION` / `WinError 32`.
* TurboQuant KV types on non-Metal backends — evidence from the fork:
  * CPU: `ggml-cpu.c` registers `quantize_row_turbo{2,3,4}_0_ref` and scalar `ggml_vec_dot_turbo*` implementations (lines 220–230, 444–457, 3550–3600) → **functionally present but scalar/slow**.
  * Vulkan: shaders/pipelines exist for `turbo3_0` (dequant, get_rows, copy); `turbo2`/`turbo4` coverage is **not** evident.
  * CUDA has full `turbo` attention template instances — irrelevant here (no NVIDIA).
  * CPU flash attention with TurboQuant KV is **unverified**; the safe Windows default is `f16` or `q8_0` KV with flash-attn off.
* The `LOCALCODE_SERVER_FLAVOR=vanilla` escape hatch (`runtime.py:461`) already emits a minimal stock-CPU command — a legitimate bootstrap path for the Windows CPU tier while the fork is validated.

### 3.5 Terminal / TUI
* The TUI is opencode’s; it already contains Windows-aware shell selection (`packages/core/src/shell/select.ts` handles `win32`, `powershell`/`pwsh`, Git Bash discovery), PowerShell shell-scan and safety tests, and a native Windows `process-daemon`. This is the single biggest de-risking discovery of the audit.
* Open questions to verify on Windows: ConPTY behaviour under `conhost` vs Windows Terminal, ANSI/UTF-8 code page (`chcp 65001`, `PYTHONUTF8=1`, `PYTHONIOENCODING`), keybindings, resize events, and the snapshot-based e2e journeys (`tests/e2e/__snapshots__`) which are ANSI-diff sensitive.

### 3.6 Filesystem, paths, editing
* `paths.contain_write_path` / `is_within` use `Path.resolve()` + `is_relative_to` — **correct** on Windows for drive-letter and UNC paths, but insensitive to case differences (`C:\Proj` vs `c:\proj`) and to junctions/reparse points. Needs `os.path.normcase` comparison and a junction/reparse-point check so a junction inside the repo cannot escape the workspace.
* `write_private` uses `os.open(..., 0o600)`; on Windows the mode is ignored → no ACL hardening (see 3.1).
* CRLF: the editing tools (`edit`, `apply_patch`) are opencode code; the plugin’s stub scan and change detection read text with `\n` splitting, which is fine, but line-ending preservation must be verified or Windows edits will silently rewrite whole files.
* Long paths (`>260` chars) and directories with spaces/unicode need explicit tests.
* `localcode.ts:projectCheck()` looks for `.venv/bin/python` / `venv/bin/python` and falls back to `python3` — on Windows the paths are `.venv\Scripts\python.exe` and `py`/`python`.

### 3.7 Shell execution and safety
* The `bash` tool will become the PowerShell/CMD shell on Windows (opencode already selects it). The localcode plugin’s guards are POSIX-regex based: `npm run dev|vite|http.server|uvicorn` etc. Windows equivalents (`npm.cmd`, `npx vite`, `python -m http.server`, `dotnet run`, `Start-Process`) and PowerShell idioms (`Start-Job`, `&`) are not covered → the foreground-server guard and the “check passed” heuristics (`pytest`, `npm test` only) will under-fire.
* Destructive-command confirmation lives in opencode’s permission layer plus `config.safety` (`confirm_destructive`, `jail_to_project`, `auto_approve_agent`). Windows adds `del`/`Remove-Item -Recurse`, `rd /s`, `format`, `reg add`, `Set-ExecutionPolicy`, installers (`.msi`, `winget`, `choco`), and elevation attempts — all need explicit rules and an audit log.
* Agent may run `powershell -ExecutionPolicy Bypass -File <downloaded>.ps1`. Must be classified as “download execution” and require inspection + approval.

### 3.8 Downloads and model storage
* `transfer.py`/`bootstrap.py` resume via HTTP ranges — portable. Risks: path length on deep HF filenames, `os.replace` on the same volume (fine), and Defender scanning a 10 GB write.
* Model directory default `~/.local/share/localcode/models`; on Windows `%LOCALAPPDATA%\LocalCode\models` (or `%USERPROFILE%\.localcode\models`) is the conventional location, and must be overridable (`LOCALCODE_MODEL_DIR` already exists).
* Disk-free check before a 10 GB download is not obviously enforced — add on Windows.

---

## 4. Features reusable unchanged

These are portable or require only a data-source swap, and should be kept as-is to preserve architecture:

1. **Supervisor control API** (`/catalog`, `/quants`, `/status`, `/select`, `/cancel`, `/progress`, `/server`, `/bench`) and its token auth — pure `http.server` + JSON.
2. **Port discovery / attach model** (`ui/ports.py`, `launch.attach`) — `socket`-based, portable. (Note: Windows will raise a firewall prompt if anything binds non-loopback; keep `127.0.0.1`.)
3. **`ui/gateway.py`** byte relay — `select.select` on *sockets* is supported on Windows (only fds/pipes fail); no change needed.
4. **Model catalog and quant metadata** (`models_catalog.py`, `hf_quants.py`, `split_gguf.py`) — data + HTTP.
5. **`fit.py` math and `recommend()` ranking** — reusable with a Windows `gpu_budget_gb`/RAM probe and recalibrated overheads.
6. **`runtime.py` budgeting machinery** — GGUF header parsing, KV bytes/token, ctx ladder, `apply_param_overrides`, `validate_model_memory`, streaming chat client with tool-call assembly.
7. **Download manager** (`bootstrap.py` threads, cancel, integrity verify, `transfer.py` ranges).
8. **Discipline plugin** (`localcode.ts` gate logic) — 1 061 lines of pure-ish TS logic, unit-tested in `tests/ui/*.test.ts`; only the shell regexes, `projectCheck` interpreter paths and `pbcopy` need Windows variants.
9. **`server.ts` adapter** — opencode v2 hook wiring, `todowrite` tool registration; platform-agnostic.
10. **Config system** (`config.py` TOML, project `[safety]` overrides, atomic writes).
11. **Workspace containment logic** (`paths.py`) — with junction/case hardening.
12. **Events/redaction** (`events.py`, `redaction.py`) — JSONL audit log, already the artifact Windows safety needs.
13. **Skills, MCP importer, reasoning capabilities, warm-up, thinking-mode policy.**
14. **opencode runtime itself** (fork `bbbeb91`) — already Windows-capable; reusing it preserves the entire UI, agent loop, tool set and permission UX.

---

## 5. Features requiring replacement

| Feature | Current | Windows replacement |
|---|---|---|
| Platform gate | `platform_problem()` Darwin/arm64 | accept `win32`+`AMD64`, keep a clear failure for unsupported |
| Physical RAM | `sysctl hw.memsize` | `GlobalMemoryStatusEx` via `ctypes` (+ `Win32_ComputerSystem` fallback) |
| GPU/memory budget | Metal working set × 2/3–3/4 | system-RAM budget with explicit Windows reserve; VRAM detected but not counted as free |
| Memory pressure | `kern.memorystatus_vm_pressure_level` | committed-bytes headroom poll + per-process working set; warn/kill thresholds |
| Hard memory cap | jetsam `memorystatus_control` | Job Object `ProcessMemoryLimit` (soft: warn + controlled restart), fallback watchdog |
| Thermal | `pmset -g therm` | advisory only: none (document) or `Win32_PerfFormattedData_Counters_ThermalZoneInformation` best-effort |
| Process groups | `start_new_session`, `killpg`, `pass_fds` lease | Job Object + `CREATE_NEW_PROCESS_GROUP`; owner lease via an anonymous pipe handle or a heartbeat file + parent PID check |
| Signals | SIGINT/SIGTERM/SIGHUP | `SetConsoleCtrlHandler`, `CTRL_*_EVENT`, `JobObject` termination; `atexit` + named-mutex watchdog |
| `llama-server` | Mach-O arm64 | CMake + MSVC build: CPU (AVX2) tier; optional Vulkan tier; `ggml-*.dll` alongside `.exe` |
| `localcode-ui` | Bun darwin-arm64 | `OPENCODE_TARGET=win32-x64` build of the pinned fork; rename to `localcode-ui.exe`; validate plugins load without `node_modules` |
| Clipboard | `pbcopy` | `clip.exe` (or PowerShell `Set-Clipboard`) |
| Voice | `say`, whisper Metal, `avfoundation` | Windows SAPI via PowerShell for TTS (optional); whisper.cpp CPU or “off”; mic capture via `sounddevice` extra (optional) |
| Wheel/packaging | `macosx_13_0_arm64` | `win_amd64` wheel; or (recommended) a self-contained PowerShell installer + zip with a bundled venv/`uv` |
| Build scripts | bash + macOS binutils | `scripts/windows/*.ps1` (build llama-server, build UI, hash, package) |
| Shell guards | POSIX regex | PowerShell/CMD aware: program-position matching for `npm.cmd`, `npx`, `dotnet run`, `python -m http.server`, `Start-Process`; destructive verbs (`Remove-Item`, `del`, `rd /s`, `reg`, `Set-ExecutionPolicy`, `winget install`) |
| Check runner | `.venv/bin/python`, `python3` | `.venv\Scripts\python.exe`, `py -3`, `python`; `npm.cmd run build` |
| Paths | `.local/share` | `%LOCALAPPDATA%\LocalCode` for state/models, `%APPDATA%` for config, project-local `.localcode` unchanged |

---

## 6. Technical risks

| ID | Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|---|
| R1 | TurboQuant KV types on CPU/Vulkan are slow or unsupported (flash-attn path) | High | High (memory budget) | Default Windows KV = `f16` (CPU) / `q8_0` (Vulkan if stable); make `turbo*` an explicit, tested opt-in; validate with a real load+generate on this PC before exposing |
| R2 | `localcode-ui` win32-x64 build fails or misbehaves at the pinned commit | Medium | High (no UI) | Build natively on Windows with Bun; keep `OPENCODE_TARGET=win32-x64`; if blocked, ship the Python-side non-TUI path (`runtime.chat_once` + a minimal CLI) as a documented fallback while the binary is fixed |
| R3 | Radeon iGPU Vulkan is unstable or slower than CPU | Medium | Medium | CPU is the default backend; Vulkan is opt-in behind a smoke test (`load + 64-token generate + tool call`) with automatic fallback |
| R4 | 16 GB budget over-committed → swap storm / OOM | High if uncalibrated | High | Recalibrate `fit.py` for Windows (reserve = max(4 GB, 25%)); hard-refuse models whose weights + min KV exceed budget; enforce with a Job Object |
| R5 | Orphaned `llama-server` holds port + RAM after a crash | High without Job Objects | High | Job Object `KILL_ON_JOB_CLOSE`; startup reconciliation of stale PID + port; document manual `taskkill` |
| R6 | Permission gaps in a PowerShell world | Medium | High (safety) | Port opencode permission patterns; add Windows destructive/install/download-execution rules; log every command; default-deny outside workspace |
| R7 | Verification dishonesty: check heuristics don’t recognise PowerShell test/build commands | Medium | High (product promise) | Explicit `pwsh` check detection + “ran / passed / failed” provenance in tool metadata; never report success without an exit code |
| R8 | Calibration drift between macOS and Windows model guidance | Certain | Medium | Windows-specific model guide + `verify_models.ps1` gate on this machine; mark unmeasured entries as unmeasured |
| R9 | Antivirus/SmartScreen blocks unsigned binaries; Defender slows 10 GB writes | Medium | Medium | Document; provide hashes; suggest an exclusion for the models dir (user-initiated only) |
| R10 | Upstream drift: patches/models only gated on macOS CI | Certain | Medium | Add Windows CI job (pytest subset + plugin TS tests + a canned-server smoke test) |
| R11 | License/attribution mistakes | Low | High (legal) | Keep Apache-2.0 `LICENSE`, `NOTICE`, `PATCHES.md`, opencode (MIT) and llama.cpp (MIT) notices; add a `MODIFICATIONS.md` |
| R12 | Performance expectations: no Metal, no unified memory, ~50 GB/s DDR4 | Certain | Medium | Document realistic tok/s; recommend quant sizes that fit; never advertise Mac speeds |

---

## 7. Recommended porting strategy

### 7.1 Principles
1. **Fork, don't rewrite.** Keep the launcher/supervisor/catalog architecture, file names and process model. Add a compatibility layer; do not fork whole modules.
2. **One platform seam.** New package `src/localcode/platform/` with `sysinfo.py` (RAM, CPU, GPU/Vulkan detection), `proc.py` (Job Objects, spawn, terminate, lease), `shell.py` (PowerShell/CMD invocation + guards), `paths_windows.py` (LOCALAPPDATA, ACL, junctions), `download.py` (disk check, retry). Existing modules import from it and keep a Darwin branch, so the macOS behaviour stays byte-identical.
3. **Two rebuilt artifacts, built by script, not committed.** `llama-server.exe` (+ `ggml-*.dll`) via CMake/MSVC with `-DGGML_VULKAN=OFF` default and a separate `-DGGML_VULKAN=ON` profile; `localcode-ui.exe` via the pinned opencode fork. Both produced into `build/windows/` (git-ignored) with SHA-256 manifests.
4. **CPU-first inference.** No CUDA. CPU backend is the supported default; Vulkan is detected, smoke-tested, opt-in, and auto-disabled on failure. TurboQuant KV stays off by default on Windows until proven on this GPU/CPU.
5. **Windows-native safety.** Job Objects for containment/teardown, explicit destructive-command rules, an append-only command log (`events.jsonl` already exists), and approval prompts for anything outside the workspace, installers, downloads-as-executables, and system settings.
6. **Honesty over parity.** Where macOS gave a capability that Windows cannot reproduce (Metal working set, jetsam, precompiled Metal kernels, unified memory), the port documents the loss and degrades safely instead of emulating it.

### 7.2 Target repository layout (this workspace)

```
locacode/                      ← the fork (this tree; upstream kept intact + platform layer)
  _upstream/                   ← read-only reference clone of the original (audit only)
  src/localcode/platform/      ← NEW compat layer (win/posix dispatch)
  src/localcode/bin/           ← no Mach-O; Windows artifacts produced into build/windows/
  patches/                     ← unchanged (+ any Windows-only llama.cpp patch, numbered 0017+)
  scripts/windows/             ← build_llama_server.ps1, build_ui.ps1, package.ps1, verify_models.ps1
  install.ps1  localcode.ps1   ← setup + launcher
  WINDOWS_PORT_AUDIT.md, WINDOWS_PORT_PROGRESS.md, WINDOWS_MODELS.md, WINDOWS_BUILD.md,
  WINDOWS_INSTALL.md, WINDOWS_LIMITATIONS.md, MODIFICATIONS.md
```

### 7.3 Milestones (each small, each with its own tests)

| M | Goal | Acceptance |
|---|---|---|
| **M0** | Fork skeleton: audit docs, license/NOTICE preserved, `platform/` seam, Windows CI job stub, no behaviour change on macOS | macOS pytest subset unchanged; `import localcode` works on Windows |
| **M1** | Launch gate + Windows system probing (`sysinfo`): platform check, RAM/CPU, GPU/Vulkan detect, state dirs under `%LOCALAPPDATA%` | `localcode doctor` runs on Windows and reports correct RAM/CPU/backend |
| **M2** | Build `llama-server.exe` (CPU) and serve a small GGUF; validate KV types (`f16`, `q8_0`) and context ladder | load + generate + OpenAI `/v1/chat/completions` on this PC |
| **M3** | Build `localcode-ui.exe` (win32-x64) and launch it against M2’s server; plugin loads | TUI opens, streams a reply, `read`/`edit`/`bash` tools run in a temp repo |
| **M4** | Process model: Job Objects, teardown on crash, single-instance, cancel; supervisor signals | kill supervisor → server dies; second launch attaches; Ctrl-C cancels a running command |
| **M5** | Windows model layer: recalibrated `fit`, `recommend`, disk check, resume, unload/switch, error messages | 16 GB tier recommends something that actually fits; oversized model is refused with explanation |
| **M6** | Safety layer: permission rules for PowerShell/CMD, destructive ops, outside-workspace writes, installers, downloaded scripts; command log; audit | tests for each denied/allowed case; no silent execution |
| **M7** | Packaging & docs: `install.ps1`, `localcode.ps1`, wheel/zip, model guide, build guide, limitations; full test pass on Windows | clean-machine install from PowerShell, `localcode` runs, tests green |

### 7.4 16 GB Windows model guidance (input for Phase 3, to be validated in M5)

Windows + the agent need roughly 4–5 GB. On this machine the practical cap for **weights + KV + compute** is about **9–10 GB**, and DDR4 dual-channel (~45–50 GB/s) makes dense models above ~12 B feel slow, while MoE models stay usable only if their quantised file is small enough.

* **Recommended default:** a 7–12 B dense coding model at Q4_K_M (≈4.5–7.5 GB) at **8K context**, leaving several GB of headroom for Windows and the agent. Candidates: the catalog's `gemma-4-12b` Q4-class entry, or a Qwen3-coder-7B/14B Q4 GGUF for faster decode. Exact resident size is to be measured on this PC in M5, not assumed.
* **Enthusiast:** a small-active-parameter MoE (e.g. `Qwen3.6-35B-A3B` IQ2-class ≈10.5 GB) **only** with a short context and everything else closed — mark as “does not fit comfortably” on 16 GB Windows, unlike on a 16 GB Mac where unified memory makes it viable.
* **Refuse automatically:** anything ≥12 GB of weights, DeepSeek V4 Flash, Kolibri 78B, Flint 40B, Qwen 3.8 27B Q8, and any model whose weights + minimum context exceed the Windows budget.
* **Never auto-load** a model just because a file exists; the picker keeps its explicit confirmation.

### 7.5 Explicit non-goals
* No Metal emulation, no faked macOS checks, no silent “supported” claim before it runs on Windows.
* No mandatory Ollama/cloud/API keys; inference stays local; network only for opt-in downloads, web tools and MCP.
* No feature removal to simplify the port (voice is *degraded and documented*, not deleted; desktop notifications, `/mode`, `/decide`, `/server` stay).
* No changes to the original upstream repository; all work happens in this fork with a `MODIFICATIONS.md` entry per file touched.

---

## 8. Audit limitations

* No application code was executed in Phase 1, on macOS or Windows. Behaviour claims are from source reading, not runs.
* `localcode-ui` and `llama-server` were not built or launched; their Windows viability rests on the fork’s own Windows files (`process-daemon/src/**/windows.rs`, PowerShell shell tests, `OPENCODE_TARGET=win32-x64`, `node-pty` win32 deps) plus llama.cpp’s Vulkan/CPU backends and `cmake/x64-windows-llvm.cmake`/`win-app.cmake`.
* TurboQuant flash-attention support per backend was assessed by symbol/signature presence (`ggml-cpu.c` scalar paths; Vulkan `turbo3` shaders), **not** by running it. This is exactly why R1 must be resolved by a real load+generate before it is offered.
* Large modules (`runtime.py` 2 566 lines, `supervisor.py` 1 785, `voice.py`, `bench.py`, `importer.py`) were read selectively around platform-sensitive code; Phase 2 must re-open the specific functions it changes.
* Exact performance numbers for this Ryzen 7 5700G + Vega are unknown until M2/M3 measurements exist; no speedup or throughput claim is made in this document.

---

## 9. Decision points before Phase 2

1. **UI binary vs Python fallback** — recommended: rebuild `localcode-ui.exe` from the pinned fork (preserves the original experience); keep the Python `chat_once` path as a documented fallback only if the build proves impossible.
2. **Backend default** — recommended: CPU always works, Vulkan opt-in after a smoke test; TurboQuant KV off by default on Windows.
3. **Artifact delivery** — recommended: scripts build locally into `build/windows/` (no 100 MB+ binaries committed), with SHA-256 manifests and a `package.ps1` zip.
4. **Windows state location** — recommended: `%LOCALAPPDATA%\LocalCode\{models,run,logs}` and `%APPDATA%\LocalCode\config.toml`, keeping project-local `.localcode/` semantics unchanged.

Phase 2 starts after this audit is reviewed.
