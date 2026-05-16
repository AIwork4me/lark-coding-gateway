param(
    [switch]$WhatIf
)

$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$StateDir = Join-Path $RepoRoot ".lark_gateway"
$PidFile = Join-Path $StateDir "gateway.pid"

if (-not (Test-Path -LiteralPath $PidFile)) {
    Write-Output "gateway is not running (no pid file)"
    exit 0
}

$rawPid = (Get-Content -LiteralPath $PidFile -Raw).Trim()
$pidNumber = 0
if (-not [int]::TryParse($rawPid, [ref]$pidNumber)) {
    if ($WhatIf) {
        Write-Output "Would remove invalid pid file"
    } else {
        Remove-Item -LiteralPath $PidFile -Force
        Write-Output "removed invalid pid file"
    }
    exit 0
}

$procInfo = Get-CimInstance Win32_Process -Filter "ProcessId=$pidNumber" -ErrorAction SilentlyContinue
if (-not $procInfo -or $procInfo.CommandLine -notmatch "gateway\.py") {
    if ($WhatIf) {
        Write-Output "Would remove stale pid file"
    } else {
        Remove-Item -LiteralPath $PidFile -Force
        Write-Output "removed stale pid file"
    }
    exit 0
}

if ($WhatIf) {
    Write-Output "Would stop gateway pid=$pidNumber"
    exit 0
}

& taskkill.exe /PID $pidNumber /T /F | Out-Null
Remove-Item -LiteralPath $PidFile -Force
Write-Output "gateway stopped pid=$pidNumber"
