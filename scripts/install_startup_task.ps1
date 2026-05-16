param(
    [string]$TaskName = "LarkCodingGateway",
    [switch]$WhatIf
)

$ErrorActionPreference = "Stop"

$StartScript = Join-Path $PSScriptRoot "start_gateway.ps1"
$TaskRun = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$StartScript`""

if ($WhatIf) {
    Write-Output "Would install startup task '$TaskName'"
    Write-Output "Command: $TaskRun"
    exit 0
}

& schtasks.exe /Create /TN $TaskName /SC ONLOGON /TR $TaskRun /F | Out-Null
Write-Output "startup task installed: $TaskName"
