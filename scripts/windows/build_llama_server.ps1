#requires -Version 5.1
<#
.SYNOPSIS
    Build the vendored llama.cpp fork for Windows x64.

.DESCRIPTION
    Produces llama-server.exe, llama-bench.exe and llama-cli.exe from
    llama-cpp-turboquant/ and copies them into one stable folder
    (build\windows\llama-<backend>\bin).

    The CPU profile is the default and the only one this PC can verify:
    GGML_VULKAN=OFF, GGML_NATIVE=ON, no CUDA/HIP/SYCL.

    Toolchain: MSVC (Visual Studio 2022 with the C++ workload) is preferred
    when installed. This PC has no MSVC, so the script falls back to the
    MSYS2 MinGW-w64 GCC toolchain and links the runtime statically, which
    keeps the .exe files self-contained. Both paths emit the same artefacts.

.PARAMETER Backend
    cpu (default) or vulkan. vulkan is opt-in and untested on this hardware.

.PARAMETER Toolchain
    auto (default), msvc, or mingw.

.PARAMETER Jobs
    Parallel build jobs. 0 = let the generator decide (all cores).

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\windows\build_llama_server.ps1
#>
[CmdletBinding()]
param(
    [ValidateSet('cpu', 'vulkan')] [string] $Backend = 'cpu',
    [ValidateSet('auto', 'msvc', 'mingw')] [string] $Toolchain = 'auto',
    [string] $BuildDir,
    [string] $MingwBin = 'C:\msys64\mingw64\bin',
    [int] $Jobs = 0,
    [switch] $ConfigureOnly,
    [switch] $Clean
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$SourceDir = Join-Path $RepoRoot 'llama-cpp-turboquant'
$CMakeLists = Join-Path $SourceDir 'CMakeLists.txt'
if (-not (Test-Path $CMakeLists)) {
    throw "llama.cpp source not found: $CMakeLists"
}
if (-not $BuildDir) {
    $BuildDir = Join-Path $RepoRoot "build\windows\llama-$Backend"
}

function Find-Tool {
    param([string[]] $Names, [string[]] $Dirs = @())
    foreach ($name in $Names) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) { return $cmd.Source }
        foreach ($dir in $Dirs) {
            if (-not $dir) { continue }
            $candidate = Join-Path $dir $name
            if (Test-Path $candidate) { return $candidate }
        }
    }
    return $null
}

$LocalDirs = @((Join-Path $RepoRoot '.venv\Scripts'))
$CMake = Find-Tool -Names @('cmake.exe') -Dirs (@($LocalDirs) + @('C:\msys64\usr\bin', 'C:\Program Files\CMake\bin'))
if (-not $CMake) {
    throw 'cmake.exe not found. Install CMake (for example: .venv\Scripts\python -m pip install cmake) or add it to PATH.'
}
$CMakeDir = Split-Path -Parent $CMake
$Ninja = Find-Tool -Names @('ninja.exe') -Dirs @($LocalDirs + @($CMakeDir))

# ---- toolchain selection -------------------------------------------------
if ($Toolchain -eq 'auto') {
    $Vswhere = 'C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe'
    $Toolchain = 'mingw'
    if (Test-Path $Vswhere) {
        $hasVc = & $Vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationVersion 2>$null
        if ($hasVc) { $Toolchain = 'msvc' }
    }
    Write-Host "toolchain: auto-selected $Toolchain"
}

if ($Backend -eq 'vulkan' -and $Toolchain -eq 'mingw') {
    throw 'vulkan profile needs MSVC plus the Vulkan SDK here; the MinGW path has no Vulkan headers. Use -Toolchain msvc or -Backend cpu.'
}
if ($Toolchain -eq 'mingw' -and -not (Test-Path (Join-Path $MingwBin 'gcc.exe'))) {
    throw "MinGW gcc.exe not found in $MingwBin. Pass -MingwBin <path> (MSYS2: pacman -S mingw-w64-x86_64-gcc)."
}

$env:PATH = if ($Toolchain -eq 'mingw') { "$MingwBin;$CMakeDir;$env:PATH" } else { "$CMakeDir;$env:PATH" }

if ($Clean -and (Test-Path $BuildDir)) {
    $resolvedBuild = (Resolve-Path $BuildDir).Path
    if (-not $resolvedBuild.StartsWith($RepoRoot, [StringComparison]::OrdinalIgnoreCase)) {
        throw "refusing to delete a build directory outside the repo: $resolvedBuild"
    }
    Write-Host "clean: removing $resolvedBuild"
    Remove-Item -Recurse -Force $resolvedBuild
}

# ---- configure -----------------------------------------------------------
$vulkan = if ($Backend -eq 'vulkan') { 'ON' } else { 'OFF' }
$configureArgs = @(
    '-S', $SourceDir,
    '-B', $BuildDir,
    '-DCMAKE_BUILD_TYPE=Release',
    '-DLLAMA_BUILD_TESTS=OFF',
    '-DLLAMA_BUILD_EXAMPLES=OFF',
    '-DLLAMA_CURL=OFF',
    '-DGGML_NATIVE=ON',
    "-DGGML_VULKAN=$vulkan"
)

if ($Toolchain -eq 'mingw') {
    if (-not $Ninja) { throw 'ninja.exe not found; it is needed for the MinGW build.' }
    $configureArgs += @(
        '-G', 'Ninja',
        "-DCMAKE_MAKE_PROGRAM=$Ninja",
        "-DCMAKE_C_COMPILER=$(Join-Path $MingwBin 'gcc.exe')",
        "-DCMAKE_CXX_COMPILER=$(Join-Path $MingwBin 'g++.exe')",
        # MinGW-w64 hides CreateFile2/CREATEFILE2_EXTENDED_PARAMETERS (used by the
        # vendored cpp-httplib) below the Windows 8 API baseline. The app targets
        # Windows 10 x64, so state that baseline explicitly.
        '"-DCMAKE_C_FLAGS=-D_WIN32_WINNT=0x0A00"',
        '"-DCMAKE_CXX_FLAGS=-D_WIN32_WINNT=0x0A00"',
        '"-DCMAKE_EXE_LINKER_FLAGS=-static -static-libgcc -static-libstdc++"'
    )
} else {
    $Vswhere = 'C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe'
    $vsMajor = (& $Vswhere -latest -products * -property installationVersion 2>$null) -split '\.' | Select-Object -First 1
    $generator = if ($vsMajor -eq '18') { 'Visual Studio 18 2026' } elseif ($vsMajor -eq '17') { 'Visual Studio 17 2022' } else { 'Visual Studio 16 2019' }
    $configureArgs += @('-G', $generator, '-A', 'x64')
}

Write-Host "cmake:     $CMake ($(& $CMake --version | Select-Object -First 1))"
Write-Host "source:    $SourceDir"
Write-Host "build:     $BuildDir"
Write-Host "backend:   $Backend (GGML_VULKAN=$vulkan)"

# The MinGW linker flag is quoted as one argument; strip the quotes PowerShell keeps.
$configureArgs = $configureArgs | ForEach-Object { $_.Trim('"') }

& $CMake @configureArgs
if ($LASTEXITCODE -ne 0) { throw "cmake configure failed (exit $LASTEXITCODE)" }
if ($ConfigureOnly) { return }

# ---- build ---------------------------------------------------------------
$targets = @('llama-server', 'llama-bench', 'llama-cli')
$buildArgs = @('--build', $BuildDir, '--config', 'Release', '--target') + $targets
if ($Jobs -gt 0) { $buildArgs += @('--parallel', "$Jobs") }

& $CMake @buildArgs
if ($LASTEXITCODE -ne 0) { throw "cmake build failed (exit $LASTEXITCODE)" }

# ---- collect -------------------------------------------------------------
$outDir = Join-Path $BuildDir 'bin'
New-Item -ItemType Directory -Force -Path $outDir | Out-Null
$wanted = @('llama-server.exe', 'llama-bench.exe', 'llama-cli.exe')
$produced = Get-ChildItem -Path $BuildDir -Recurse -File -Filter '*.exe' |
    Where-Object { $wanted -contains $_.Name -and $_.FullName -notlike "$outDir*" }
foreach ($exe in $produced) {
    Copy-Item -Force $exe.FullName (Join-Path $outDir $exe.Name)
}

$missing = $wanted | Where-Object { -not (Test-Path (Join-Path $outDir $_)) }
if ($missing) { throw "build finished but these artefacts are missing: $($missing -join ', ')" }

Write-Host ''
Write-Host "artefacts in $outDir"
Get-ChildItem $outDir -Filter '*.exe' | ForEach-Object {
    '{0,-20} {1,10:N0} bytes' -f $_.Name, $_.Length
}
& (Join-Path $outDir 'llama-server.exe') --version
