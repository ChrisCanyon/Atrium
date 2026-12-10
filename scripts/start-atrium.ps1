param([string]$OpenChamberLab)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
. (Join-Path $PSScriptRoot 'openchamber-path.ps1')
if (-not $OpenChamberLab) { $OpenChamberLab = Get-OpenChamberHome -Root $root }

function Healthy([string]$url) {
    try { return (Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 4).StatusCode -eq 200 }
    catch { return $false }
}

function OpenChamberReady {
    try {
        $health = Invoke-RestMethod 'http://127.0.0.1:3000/health' -TimeoutSec 4
        return $health.isOpenCodeReady -eq $true
    } catch { return $false }
}

if (-not (Healthy 'http://127.0.0.1:8022/health')) {
    & (Join-Path $PSScriptRoot 'start-control.ps1')
}
if (-not (Healthy 'http://127.0.0.1:8021/health')) {
    & (Join-Path $PSScriptRoot 'start-gateway.ps1')
}
if (-not (Healthy 'http://127.0.0.1:8020/health')) {
    & (Join-Path $PSScriptRoot 'start-dashboard.ps1')
}
if (-not (OpenChamberReady)) {
    & (Join-Path $PSScriptRoot 'start-openchamber.ps1') -LabPath $OpenChamberLab -Restart
}
foreach ($service in @(
    @{Name = 'Control service'; Url = 'http://127.0.0.1:8022/health'},
    @{Name = 'Gateway'; Url = 'http://127.0.0.1:8021/health'},
    @{Name = 'Dashboard'; Url = 'http://127.0.0.1:8020/health'}
)) {
    if (-not (Healthy $service.Url)) { throw "$($service.Name) did not become healthy." }
}
if (-not (OpenChamberReady)) { throw 'OpenChamber did not become ready.' }
& (Join-Path $PSScriptRoot 'cluster-admin.ps1') doctor
if ($LASTEXITCODE -ne 0) { throw 'Cluster doctor reported a failure.' }
$workspace = Split-Path $OpenChamberLab -Parent
$lanLauncher = Join-Path $workspace 'tools\start-dashboard-lan.ps1'
if (Test-Path -LiteralPath $lanLauncher) {
    try { & $lanLauncher -Workspace $workspace }
    catch { Write-Warning "Dashboard LAN bridge did not start: $($_.Exception.Message)" }
}
