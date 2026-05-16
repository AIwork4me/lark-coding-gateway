param(
    [switch]$WhatIf
)

$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$StateDir = Join-Path $RepoRoot ".lark_gateway"
$PidFile = Join-Path $StateDir "gateway.pid"
$StdoutLog = Join-Path $StateDir "gateway.stdout.log"
$StderrLog = Join-Path $StateDir "gateway.stderr.log"

function Import-DotEnv {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        return
    }

    foreach ($rawLine in Get-Content -LiteralPath $Path) {
        $line = $rawLine.Trim()
        if (-not $line -or $line.StartsWith("#")) {
            continue
        }
        $idx = $line.IndexOf("=")
        if ($idx -lt 1) {
            continue
        }

        $name = $line.Substring(0, $idx).Trim()
        $value = $line.Substring($idx + 1).Trim()
        if (($value.StartsWith('"') -and $value.EndsWith('"')) -or ($value.StartsWith("'") -and $value.EndsWith("'"))) {
            $value = $value.Substring(1, $value.Length - 2)
        }
        [Environment]::SetEnvironmentVariable($name, $value, "Process")
    }
}

function Get-GatewayProcess {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        return $null
    }

    $rawPid = (Get-Content -LiteralPath $Path -Raw).Trim()
    $pidNumber = 0
    if (-not [int]::TryParse($rawPid, [ref]$pidNumber)) {
        return $null
    }

    $procInfo = Get-CimInstance Win32_Process -Filter "ProcessId=$pidNumber" -ErrorAction SilentlyContinue
    if ($procInfo -and $procInfo.CommandLine -match "gateway\.py") {
        return $procInfo
    }
    return $null
}

New-Item -ItemType Directory -Force -Path $StateDir | Out-Null
Import-DotEnv (Join-Path $RepoRoot ".env")

if (-not $env:LARK_GATEWAY_STATE_DIR) {
    $env:LARK_GATEWAY_STATE_DIR = $StateDir
}
if (-not $env:LARK_GATEWAY_DB) {
    $env:LARK_GATEWAY_DB = Join-Path $StateDir "gateway.sqlite3"
}
if (-not $env:CLAUDE_WORKING_DIR) {
    $env:CLAUDE_WORKING_DIR = $RepoRoot
}
if (-not $env:LARK_PROJECTS) {
    $env:LARK_PROJECTS = "gateway=$RepoRoot"
}

$existing = Get-GatewayProcess $PidFile
if ($existing) {
    Write-Output "gateway already running pid=$($existing.ProcessId)"
    exit 0
}
if (Test-Path -LiteralPath $PidFile) {
    if ($WhatIf) {
        Write-Output "Would remove stale pid file: $PidFile"
    } else {
        Remove-Item -LiteralPath $PidFile -Force
    }
}

$python = if ($env:PYTHON) { $env:PYTHON } else { "python" }

if ($WhatIf) {
    Write-Output "Would start gateway from $RepoRoot"
    Write-Output "Python: $python"
    Write-Output "State: $env:LARK_GATEWAY_STATE_DIR"
    Write-Output "Projects: $env:LARK_PROJECTS"
    if (-not $env:LARK_ALLOWED_SENDERS) {
        Write-Output "Warning: LARK_ALLOWED_SENDERS is empty; configure .env before production use."
    }
    exit 0
}

$proc = Start-Process `
    -FilePath $python `
    -ArgumentList @("-u", "gateway.py") `
    -WorkingDirectory $RepoRoot `
    -WindowStyle Hidden `
    -RedirectStandardOutput $StdoutLog `
    -RedirectStandardError $StderrLog `
    -PassThru

Set-Content -LiteralPath $PidFile -Value $proc.Id -Encoding ascii
Write-Output "gateway started pid=$($proc.Id)"
Write-Output "stdout: $StdoutLog"
Write-Output "stderr: $StderrLog"
