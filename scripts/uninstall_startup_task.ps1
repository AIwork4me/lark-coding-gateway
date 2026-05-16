param(
    [string]$TaskName = "LarkCodingGateway",
    [switch]$WhatIf
)

$ErrorActionPreference = "Stop"

if ($WhatIf) {
    Write-Output "Would uninstall startup task '$TaskName'"
    exit 0
}

& schtasks.exe /Delete /TN $TaskName /F | Out-Null
Write-Output "startup task uninstalled: $TaskName"
