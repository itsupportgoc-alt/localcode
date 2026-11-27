#requires -Version 5.1
<#
.SYNOPSIS
    Measure llama-server.exe on this machine: load time, RSS and context ladder.

.DESCRIPTION
    For every context size it starts llama-server.exe on loopback, waits for
    /health, records how long that took and the process working set, sends one
    chat completion, records the working set again, then stops the server.

    This is the M2 evidence for the Windows port and the numbers M5 needs to
    recalibrate model fit. Written as a script so the same matrix can be rerun
    on other hardware.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\windows\measure_m2.ps1
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)] [string] $Model,
    [string] $ServerExe = '',
    [int[]] $Contexts = @(2048, 4096, 8192, 16384),
    [ValidateSet('f16', 'q8_0')] [string] $KvType = 'f16',
    [int] $Threads = 8,
    [int] $Port = 8941,
    [int] $ReadyTimeoutSeconds = 120,
    [string] $OutFile = ''
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
if (-not $ServerExe) {
    $ServerExe = Join-Path $RepoRoot 'build\windows\llama-cpu\bin\llama-server.exe'
}
if (-not (Test-Path $ServerExe)) { throw "llama-server.exe not found: $ServerExe" }
$ModelPath = (Resolve-Path $Model).Path
if (-not $OutFile) {
    $OutFile = Join-Path $RepoRoot 'build\windows\m2-measurements.txt'
}

function Invoke-Health([int] $p) {
    try {
        $r = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$p/health" -TimeoutSec 2
        return $r.StatusCode -eq 200
    } catch { return $false }
}

$lines = New-Object System.Collections.Generic.List[string]
$lines.Add("# llama-server measurements")
$lines.Add("date:        $(Get-Date -Format s)")
$lines.Add("model:       $ModelPath")
$lines.Add("server:      $ServerExe")
$lines.Add("kv:          $($KvType) (K and V), flash-attn on")
$lines.Add("threads:     $Threads, ngl=0")
$lines.Add('')
$lines.Add('| ctx | load s | RSS after load | RSS after gen | gen s | completion tokens |')
$lines.Add('| ---: | ---: | ---: | ---: | ---: | ---: |')

foreach ($ctx in $Contexts) {
    $stdout = Join-Path $env:TEMP "llama-server-$ctx.out.log"
    $stderr = Join-Path $env:TEMP "llama-server-$ctx.err.log"
    $serverArgs = @(
        '--model', $ModelPath,
        '--ctx-size', "$ctx",
        '--threads', "$Threads",
        '--n-gpu-layers', '0',
        '--cache-type-k', $KvType,
        '--cache-type-v', $KvType,
        '--flash-attn', 'on',
        '--host', '127.0.0.1',
        '--port', "$Port"
    )

    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $proc = Start-Process -FilePath $ServerExe -ArgumentList $serverArgs -PassThru -NoNewWindow `
        -RedirectStandardOutput $stdout -RedirectStandardError $stderr
    try {
        $ready = $false
        while ($sw.Elapsed.TotalSeconds -lt $ReadyTimeoutSeconds) {
            if ($proc.HasExited) { throw "server exited during load (exit $($proc.ExitCode)); see $stderr" }
            if (Invoke-Health $Port) { $ready = $true; break }
            Start-Sleep -Milliseconds 100
        }
        if (-not $ready) { throw "server not ready after $ReadyTimeoutSeconds s; see $stderr" }
        $loadSeconds = [math]::Round($sw.Elapsed.TotalSeconds, 2)
        $proc.Refresh()
        $rssLoad = [math]::Round($proc.WorkingSet64 / 1MB, 0)

        $body = @{
            messages    = @(@{ role = 'user'; content = 'In one sentence, what is a KV cache?' })
            max_tokens  = 64
            temperature = 0
        } | ConvertTo-Json -Depth 5
        $genSw = [System.Diagnostics.Stopwatch]::StartNew()
        $resp = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/v1/chat/completions" -Method Post `
            -ContentType 'application/json' -Body $body -TimeoutSec 120
        $genSeconds = [math]::Round($genSw.Elapsed.TotalSeconds, 2)
        $proc.Refresh()
        $rssGen = [math]::Round($proc.WorkingSet64 / 1MB, 0)
        $completion = if ($resp.usage) { $resp.usage.completion_tokens } else { 0 }

        $lines.Add("| $ctx | $loadSeconds | $rssLoad MiB | $rssGen MiB | $genSeconds | $completion |")
        Write-Host ("ctx={0,-6} load={1,5}s rss={2,5} MiB gen={3,4}s tokens={4}" -f $ctx, $loadSeconds, $rssGen, $genSeconds, $completion)
        if ($ctx -eq $Contexts[0]) {
            $answer = $resp.choices[0].message.content
            $lines.Add('')
            $lines.Add("first reply (ctx $ctx): " + ($answer -replace '\s+', ' '))
            $lines.Add('')
        }
    } finally {
        if ($proc -and -not $proc.HasExited) {
            Stop-Process -Id $proc.Id -Force
            $proc.WaitForExit(5000) | Out-Null
        }
    }
}

New-Item -ItemType Directory -Force -Path (Split-Path -Parent $OutFile) | Out-Null
$lines | Set-Content -Path $OutFile -Encoding utf8
Write-Host ''
Write-Host "written: $OutFile"
Get-Content $OutFile
