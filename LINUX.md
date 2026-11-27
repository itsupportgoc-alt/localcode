# LocalCode on Linux

LocalCode runs fully offline on Linux x86_64 and aarch64. It is the same agent
as the macOS and Windows builds: the local model server, the terminal UI and the
tool loop all run on this machine, and nothing is sent to a cloud service.

Linux support here means: the platform gate accepts Linux, the wheel is tagged
`linux_<arch>` (it carries ELF binaries), and there is a from-source installer
plus a CI job that publishes ready-made artefacts.

## Requirements

| | |
|---|---|
| Architecture | `x86_64` or `aarch64` |
| libc | glibc 2.28 or newer (Ubuntu 20.04+, Debian 10+, Fedora 29+) |
| Python | 3.10+, 64-bit |
| Build tools (source install only) | `cmake`, a C/C++ compiler, `git`, `curl` |
| `bun` (source install only) | 1.4.2 or newer, to build the UI binary — <https://bun.sh> |
| RAM | 8 GB minimum, 16 GB+ comfortable |
| Disk | ~4 GB for a capable model, ~1.5 GB for a small one |

## Install from a release artifact

Download the wheel from the [releases page](https://github.com/mjwsolo/localcode/releases):

```bash
python3 -m venv ~/.local/share/localcode/venv
~/.local/share/localcode/venv/bin/pip install ~/Downloads/localcode-*-linux_x86_64.whl
ln -sf ~/.local/share/localcode/venv/bin/localcode ~/.local/bin/localcode
localcode doctor
```

`platform_problem` must be `null`. If it is not, the message says why
(32-bit Python, unsupported architecture, or an old glibc).

The `.tar.gz` next to the wheel contains `llama-server` and `localcode-ui`. They
are only needed if you want to drop them elsewhere; the wheel already includes
them.

## Install from source

```bash
git clone <repo> localcode
cd localcode
scripts/install_linux.sh                 # build everything and install for this user
```

Useful variants:

```bash
scripts/install_linux.sh --venv ~/venvs/localcode   # isolate the install in a venv
scripts/install_linux.sh --skip-ui                 # reuse an existing localcode-ui
scripts/install_linux.sh --artifacts-only          # build, install nothing
BACKEND=cuda scripts/install_linux.sh              # NVIDIA GPU build of llama-server
BACKEND=vulkan scripts/install_linux.sh            # Vulkan build
```

What the script does: builds `llama-server` from `llama-cpp-turboquant/`, builds
`localcode-ui` from the fork commit pinned in `src/localcode/ui/FORK_COMMIT`,
bundles both into the wheel, then installs it (`--user` by default) and links
`~/.local/bin/localcode`.

It never runs `sudo`. When a tool is missing it prints the package command for
your distribution and stops.

## Run

```bash
cd ~/your-project
localcode                      # model picker on first run
localcode --model qwen2.5-0.5b-instruct-q4_k_m
localcode ~/another-project    # open a specific folder
localcode doctor               # installation report
localcode api                  # OpenAI-compatible endpoint for the local model
localcode audit --scope SCOPE.md   # authorized, scope-checked security review
```

`localcode audit` needs neither the UI binary nor a model: it is a Python wrapper
around the local tools, so it works on a headless server too. See
[SECURITY-AUDIT.md](SECURITY-AUDIT.md) for the scope file and the tool catalogue.

## Audit tooling on Linux

The audit mode looks for these on `PATH` and reports the ones it cannot find:

| Category | Tools |
| --- | --- |
| `dns` | `dig` (`dnsutils` / `bind-utils`) |
| `surface`, `vuln` | `nmap` (`nmap`) |
| `tls`, `validation` | `openssl` (`openssl`) |
| `web` | `curl` (`curl`) |
| `vuln` (extra) | `nuclei` (optional, from ProjectDiscovery releases) |
| `forensics` | `/var/log/auth.log` or `/var/log/secure`; `journalctl` on systemd |

Install what you need; nothing is installed for you:

```bash
sudo apt-get install -y nmap dnsutils openssl curl    # Debian/Ubuntu
sudo dnf install -y nmap bind-utils openssl curl      # Fedora
sudo pacman -S --needed nmap bind-tools openssl curl   # Arch
```

The first run downloads or asks you to pick a model into
`~/.local/share/localcode/models`.

## Where state lives

Linux keeps the original XDG-style layout (unchanged from the macOS release):

```
~/.localcode/                            config.toml, global state
~/.local/share/localcode/models/         GGUF weights
~/.local/share/localcode-agent/run/      supervisor log, auth, session config
```

`LOCALCODE_STATE_DIR`, `LOCALCODE_CONFIG_DIR`, `LOCALCODE_MODEL_DIR` and
`LOCALCODE_AGENT_RUN_DIR` override those paths.

## Linux-specific changes

What was changed for Linux, and what was deliberately left alone.

| Area | File | Change |
|---|---|---|
| Launch gate | `src/localcode/diagnostics.py` | new `Linux` branch: 64-bit Python, `x86_64`/`amd64`/`aarch64`/`arm64`, glibc ≥ 2.28 when a version is reported; `libc` is an argument so both cases are tested on any host |
| Gate message | `SUPPORTED_PLATFORMS`, `src/localcode/entrypoint.py` | the refusal text now lists Linux |
| Wheel tag | `setup.py` | `linux_<arch>` instead of a universal tag, because the wheel carries ELF binaries |
| `llama-server` build | `scripts/linux/build_llama_server.sh` | mirrors `scripts/windows/build_llama_server.ps1`: Release, `GGML_NATIVE=ON`, `LLAMA_CURL=OFF`, backend selectable |
| Installer | `scripts/install_linux.sh` | toolchain check, both builds, wheel, `--user` or `--venv` install, `~/.local/bin` link |
| Release artifacts | `.github/workflows/linux-release.yml` | builds on `ubuntu-22.04` (glibc 2.35 floor), uploads wheel + tarball + `SHA256SUMS` |
| Audit forensics | `src/localcode/audit/runner.py` | reads `/var/log/auth.log` or `/var/log/secure`, or `journalctl -u ssh -u sshd` |

Deliberately unchanged:

- the macOS branches and paths (`~/.localcode`, `~/.local/share/...`) are still the
  default for every non-Windows platform, so a Linux install looks like a macOS one
- Windows-specific code (`win32` paths, `msvcrt` locks, `.exe` names) is untouched
- `ui/supervisor.py` still uses `fcntl`, `SIGHUP` and POSIX process semantics — this
  is what Linux wants, and what Windows still needs its M4 work for
- no dependency was added; the audit mode uses the standard library only

## Troubleshooting

| Symptom | Fix |
|---|---|
| `localcode: this build runs on …` | the gate refused the platform; run `localcode doctor` and read `platform_problem` |
| `glibc 2.xx is too old` | build from source on this machine (`scripts/install_linux.sh`) instead of using the release wheel |
| `pip` says *externally managed environment* | use `--venv ~/venvs/localcode`, or a distro-packaged venv |
| `the app binary (localcode-ui) is missing` | `scripts/install_linux.sh --skip-llama` rebuilds just the UI, or set `LOCALCODE_UI_BIN=/path/to/localcode-ui` |
| bun is required | `curl -fsSL https://bun.sh/install | bash`, then re-run |
| slow or OOM on a 26B model | pick a smaller model; `llama-server` needs the weights plus KV cache in RAM |

## What is not verified

The Linux path was written and its platform logic is covered by tests, but no
Linux machine was available when it was added, so these are **unverified until
CI runs them**:

- a real `scripts/install_linux.sh` run end to end on Debian/Ubuntu/Fedora/Arch
- GPU backends (`BACKEND=cuda`, `BACKEND=vulkan`)
- aarch64 (the code path and wheel tag exist; nobody has built it)
- the packaged UI binary's terminal behaviour across terminal emulators

The `Linux build` workflow (`.github/workflows/linux-release.yml`) is the check
that proves the build on `ubuntu-22.04`.
