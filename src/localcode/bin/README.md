# `bin/` on the Windows port

The upstream repository commits two Mach-O arm64 binaries here:
`llama-server` (the TurboQuant llama.cpp fork) and `localcode-ui` (the opencode
v2 fork). Neither can run on Windows, and a 100 MB+ binary in git is not a
portable artifact.

On this fork:

* `localcode-ui.exe` and `llama-server.exe` are **built by script** into
  `build/windows/` (see `WINDOWS_BUILD.md`, milestone M2/M3) and are git-ignored.
* `localcode/ui/__init__.py` resolves `localcode-ui.exe` on Windows, and
  `localcode.bootstrap` resolves `llama-server.exe` from this directory, then
  from `%LOCALAPPDATA%\LocalCode\`.
* Nothing here is copied from the macOS release, and no Metal bundle is used.

Until M2/M3 land, a Windows checkout has no model server or UI binary; the
Python layer (paths, probing, catalog, diagnostics) runs without them.
